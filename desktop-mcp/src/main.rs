// desktop-mcp — the daemon half of the Llamora KWin bridge (issue #49).
//
// Owns the session D-Bus service `org.fedora.Agentic.KWin` that the kwin-bridge
// KWin script talks to, and speaks MCP (Model Context Protocol) over stdio so
// any MCP client (pi, etc.) can observe and drive Plasma windows.
//
// Protocol with the KWin script (plugins/kwin-bridge/contents/code/main.js):
//   - KWin -> daemon:  UpdateState(string)   JSON window snapshot, pushed on
//     every workspace signal (window add/remove/activate) and once at startup.
//   - daemon -> KWin:  GetCommand() -> string
//     The script polls this every 100 ms. The daemon replies with one queued
//     action (JSON), `""` when idle, or `__refresh__` to ask KWin to push a
//     fresh state snapshot — used when the daemon has never received one
//     (e.g. right after startup, so list_windows isn't empty until the next
//     window event).
//
// stdout is reserved for JSON-RPC; all logging goes to stderr.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use zbus::interface;

const DBUS_SERVICE: &str = "org.fedora.Agentic.KWin";
const DBUS_PATH: &str = "/org/fedora/Agentic/KWin";
const REFRESH_SENTINEL: &str = "__refresh__";
const MAX_QUEUE: usize = 64;
const CONSUME_TIMEOUT: Duration = Duration::from_secs(2);
const PROTOCOL_VERSION: &str = "2024-11-05";

// ---------------------------------------------------------------------------
// Shared state (MCP stdio thread pushes commands, D-Bus thread pops them)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct Geometry {
    #[serde(default)]
    x: i32,
    #[serde(default)]
    y: i32,
    #[serde(default)]
    width: i32,
    #[serde(default)]
    height: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct WindowInfo {
    id: String,
    #[serde(default)]
    title: String,
    #[serde(default, rename = "app_id")]
    app_id: String,
    #[serde(default)]
    desktop: i32,
    #[serde(default)]
    geometry: Geometry,
}

#[derive(Debug, Deserialize)]
struct StatePayload {
    #[serde(default)]
    windows: Vec<WindowInfo>,
    #[serde(default)]
    active: Option<WindowInfo>,
}

#[derive(Default)]
struct BridgeState {
    windows: Vec<WindowInfo>,
    active: Option<WindowInfo>,
    /// True once at least one UpdateState push has been received.
    state_received: bool,
    received_at: Option<Instant>,
    /// Commands queued for the KWin script, FIFO.
    queue: VecDeque<String>,
    /// Number of commands actually delivered via GetCommand (so MCP tool
    /// calls can report whether KWin has consumed the command yet).
    consumed: u64,
}

type Shared = Arc<Mutex<BridgeState>>;

// ---------------------------------------------------------------------------
// D-Bus service side
// ---------------------------------------------------------------------------

struct KWinBridge {
    state: Shared,
}

#[interface(name = "org.fedora.Agentic.KWin")]
impl KWinBridge {
    /// KWin pushes a JSON window snapshot here. Never fails the call: a
    /// malformed payload is logged and ignored so a bad push can't break the
    /// bridge loop.
    async fn update_state(&self, payload: &str) {
        match serde_json::from_str::<StatePayload>(payload) {
            Ok(p) => {
                let mut s = self.state.lock().unwrap();
                s.windows = p.windows;
                s.active = p.active;
                s.state_received = true;
                s.received_at = Some(Instant::now());
                eprintln!(
                    "desktop-mcp: state updated ({} window(s))",
                    s.windows.len()
                );
            }
            Err(e) => {
                eprintln!("desktop-mcp: malformed UpdateState payload: {e}");
            }
        }
    }

    /// The KWin script polls this every 100 ms. Returns one queued command,
    /// `__refresh__` if the daemon has never seen a state push, or `""`.
    async fn get_command(&self) -> String {
        let mut s = self.state.lock().unwrap();
        if !s.state_received {
            return REFRESH_SENTINEL.to_string();
        }
        match s.queue.pop_front() {
            Some(cmd) => {
                s.consumed += 1;
                eprintln!("desktop-mcp: delivered command {cmd}");
                cmd
            }
            None => String::new(),
        }
    }
}

async fn run_dbus(state: Shared) -> zbus::Result<()> {
    let conn = zbus::Connection::session().await?;
    conn.object_server()
        .at(DBUS_PATH, KWinBridge { state })
        .await?;
    // Default flags: fails if the name is already owned — a stale second
    // daemon should not silently steal the bridge.
    conn.request_name(DBUS_SERVICE).await?;
    eprintln!("desktop-mcp: listening on {DBUS_SERVICE} (path {DBUS_PATH})");
    // Keep the connection and object server alive until the process exits.
    loop {
        tokio::time::sleep(Duration::from_secs(3600)).await;
    }
}

// ---------------------------------------------------------------------------
// MCP (stdio JSON-RPC 2.0) side
// ---------------------------------------------------------------------------

fn tool(name: &str, description: &str, schema: Value) -> Value {
    json!({
        "name": name,
        "description": description,
        "inputSchema": schema,
    })
}

fn str_prop(desc: &str) -> Value {
    json!({"type": "string", "description": desc})
}

fn tools_list() -> Value {
    json!([
        tool("list_windows",
             "List all normal Plasma windows with id, title, app_id, desktop and geometry, plus the currently active window.",
             json!({"type": "object", "properties": {}, "required": []})),
        tool("get_active_window",
             "Get the currently active/focused window.",
             json!({"type": "object", "properties": {}, "required": []})),
        tool("focus_window",
             "Focus/raise the window with the given id (as reported by list_windows).",
             json!({"type": "object", "properties": {"window_id": str_prop("Window id, e.g. \"1234-56\"")}, "required": ["window_id"]})),
        tool("move_window",
             "Move the window with the given id to the given screen coordinates.",
             json!({"type": "object", "properties": {
                 "window_id": str_prop("Window id, e.g. \"1234-56\""),
                 "x": {"type": "integer", "description": "Target x coordinate"},
                 "y": {"type": "integer", "description": "Target y coordinate"},
             }, "required": ["window_id", "x", "y"]})),
        tool("minimize_window",
             "Minimize the window with the given id.",
             json!({"type": "object", "properties": {"window_id": str_prop("Window id, e.g. \"1234-56\"")}, "required": ["window_id"]})),
        tool("maximize_window",
             "Maximize (and horizontally+vertically tile) the window with the given id.",
             json!({"type": "object", "properties": {"window_id": str_prop("Window id, e.g. \"1234-56\"")}, "required": ["window_id"]})),
        tool("screenshot_window",
             "Capture a screenshot of the window with the given id. Focuses the window so it is in front, waits until KWin confirms it is active, then captures it headlessly with Spectacle to a PNG file and returns the saved path (the image is not inlined — read it back from the path).",
             json!({"type": "object", "properties": {
                 "window_id": str_prop("Window id, e.g. \"1234-56\""),
                 "decorations": {"type": "boolean", "description": "Include window decorations (default true)."},
                 "shadow": {"type": "boolean", "description": "Include window drop shadow (default true)."},
                 "delay_ms": {"type": "integer", "description": "Optional delay in milliseconds before capturing."},
                 "path": str_prop("Optional output .png path (default: /tmp/llamora-screenshots/<app>-<timestamp>.png)"),
             }, "required": ["window_id"]})),
    ])
}

/// Push an action command for the KWin script and wait briefly for KWin to
/// consume it, so the MCP client gets feedback on whether the action landed.
fn dispatch_action(state: &Shared, cmd: Value) -> Value {
    let cmd_str = cmd.to_string();
    let consumed_before;
    {
        let mut s = state.lock().unwrap();
        if s.queue.len() >= MAX_QUEUE {
            s.queue.pop_front();
        }
        s.queue.push_back(cmd_str.clone());
        consumed_before = s.consumed;
    }

    let start = Instant::now();
    let mut consumed = false;
    while start.elapsed() < CONSUME_TIMEOUT {
        std::thread::sleep(Duration::from_millis(50));
        if state.lock().unwrap().consumed > consumed_before {
            consumed = true;
            break;
        }
    }

    let action = cmd.get("action").and_then(Value::as_str).unwrap_or("?");
    if consumed {
        json!({"ok": true, "detail": format!("action '{action}' executed by KWin")})
    } else {
        json!({
            "ok": false,
            "detail": format!(
                "action '{action}' queued but not yet consumed by KWin — \
                 is the kwin-bridge script enabled and KWin running?"
            )
        })
    }
}

fn window_id_arg(args: &Value) -> Result<String, String> {
    args.get("window_id")
        .and_then(Value::as_str)
        .map(String::from)
        .ok_or_else(|| "missing required argument 'window_id'".to_string())
}

// ---------------------------------------------------------------------------
// screenshot_window — focus a window, then capture it with Spectacle
// ---------------------------------------------------------------------------

/// Build a unique, human-friendly output path under <tmp>/llamora-screenshots.
fn screenshot_output_path(app_id: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join("llamora-screenshots");
    let _ = std::fs::create_dir_all(&dir);
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let safe_app: String = {
        let s: String = app_id
            .chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                    c
                } else {
                    '_'
                }
            })
            .collect();
        if s.is_empty() {
            "window".to_string()
        } else {
            s
        }
    };
    dir.join(format!("{safe_app}-{ts}.png"))
}

/// Capture a screenshot of a window: focus it (so it is in front), wait until
/// KWin confirms it is the active window, then capture it headlessly with
/// Spectacle. Spectacle's `-r` region mode is interactive-only and cannot take
/// coordinates, so the reliable headless path is `-a` (capture the *active*
/// window) after focusing. The PNG is written to disk and its path returned;
/// the image itself is not inlined (the caller reads it back from the path).
fn screenshot_window(state: &Shared, args: &Value) -> Value {
    let id = match window_id_arg(args) {
        Ok(id) => id,
        Err(e) => return json!({"ok": false, "detail": e}),
    };

    // Look up the window first; fail early if we have no state or it is gone.
    let (app_id, title, geometry) = {
        let s = state.lock().unwrap();
        if !s.state_received {
            return json!({"ok": false, "detail": "no state received from KWin yet — is the kwin-bridge KWin script installed and enabled?"});
        }
        match s.windows.iter().find(|w| w.id == id) {
            Some(w) => (w.app_id.clone(), w.title.clone(), w.geometry.clone()),
            None => {
                return json!({"ok": false, "detail": format!("window '{id}' not found in the current window list")});
            }
        }
    };

    // Focus the window so Spectacle's active-window capture grabs the right one.
    let focus = dispatch_action(state, json!({"action": "focus", "window_id": id}));
    if focus.get("ok").and_then(Value::as_bool) != Some(true) {
        let detail = focus
            .get("detail")
            .and_then(Value::as_str)
            .unwrap_or("focus action did not complete");
        return json!({"ok": false, "detail": format!("could not focus window before capture: {detail}")});
    }

    // Poll until KWin reports this window as active (confirms the raise landed).
    let deadline = Instant::now() + Duration::from_secs(2);
    let mut active_confirmed = false;
    while Instant::now() < deadline {
        let is_active = {
            let s = state.lock().unwrap();
            s.active.as_ref().map(|a| a.id.as_str()) == Some(id.as_str())
        };
        if is_active {
            active_confirmed = true;
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    if !active_confirmed {
        return json!({"ok": false, "detail": "window did not become active in time (it may live on another desktop or activity) — not capturing the wrong window"});
    }
    // Let the raise/focus animation settle before grabbing pixels.
    std::thread::sleep(Duration::from_millis(200));

    // Determine the output path.
    let out_path = match args.get("path").and_then(Value::as_str) {
        Some(p) if !p.is_empty() => std::path::PathBuf::from(p),
        _ => screenshot_output_path(&app_id),
    };
    if let Some(parent) = out_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }

    // Capture the active window headlessly: `-b` background, `-n` no popup,
    // `-a` active window, `-o` output file.
    let mut cmd = std::process::Command::new("spectacle");
    cmd.args(["-b", "-n", "-a", "-o"]);
    cmd.arg(&out_path);
    if args.get("decorations").and_then(Value::as_bool) == Some(false) {
        cmd.arg("-e"); // --no-decoration
    }
    if args.get("shadow").and_then(Value::as_bool) == Some(false) {
        cmd.arg("-S"); // --no-shadow
    }
    if let Some(delay) = args.get("delay_ms").and_then(Value::as_u64) {
        cmd.args(["-d", &delay.to_string()]);
    }

    let status = match cmd.status() {
        Ok(st) => st,
        Err(e) => {
            return json!({"ok": false, "detail": format!("failed to run spectacle (is it installed?): {e}")});
        }
    };
    if !status.success() {
        return json!({"ok": false, "detail": format!("spectacle exited with status {status}")});
    }

    // Confirm the capture produced a file and report its size. The image is
    // NOT inlined — the caller reads it back from `path` (e.g. an image/file
    // tool), so the tool result stays small.
    let bytes = std::fs::metadata(&out_path).map(|m| m.len()).unwrap_or(0);

    json!({
        "ok": true,
        "window_id": id,
        "title": title,
        "app_id": app_id,
        "geometry": geometry,
        "path": out_path.to_string_lossy(),
        "bytes": bytes
    })
}

fn call_tool(state: &Shared, name: &str, args: &Value) -> Value {
    match name {
        "list_windows" => {
            let s = state.lock().unwrap();
            if !s.state_received {
                return json!({"ok": false, "detail": "no state received from KWin yet — is the kwin-bridge KWin script installed and enabled?"});
            }
            json!({
                "ok": true,
                "windows": s.windows,
                "active": s.active,
            })
        }
        "get_active_window" => {
            let s = state.lock().unwrap();
            match &s.active {
                Some(w) => json!({"ok": true, "active": w}),
                None => json!({"ok": false, "detail": "no active window known"}),
            }
        }
        "focus_window" => match window_id_arg(args) {
            Ok(id) => dispatch_action(
                state,
                json!({"action": "focus", "window_id": id}),
            ),
            Err(e) => json!({"ok": false, "detail": e}),
        },
        "move_window" => {
            let id = window_id_arg(args);
            let x = args.get("x").and_then(Value::as_i64);
            let y = args.get("y").and_then(Value::as_i64);
            match (id, x, y) {
                (Ok(id), Some(x), Some(y)) => dispatch_action(
                    state,
                    json!({"action": "move", "window_id": id, "x": x, "y": y}),
                ),
                (Err(e), _, _) => json!({"ok": false, "detail": e}),
                (_, _, _) => json!({"ok": false, "detail": "missing required arguments 'x' and 'y'"}),
            }
        }
        "minimize_window" => match window_id_arg(args) {
            Ok(id) => dispatch_action(
                state,
                json!({"action": "minimize", "window_id": id}),
            ),
            Err(e) => json!({"ok": false, "detail": e}),
        },
        "maximize_window" => match window_id_arg(args) {
            Ok(id) => dispatch_action(
                state,
                json!({"action": "maximize", "window_id": id}),
            ),
            Err(e) => json!({"ok": false, "detail": e}),
        },
        "screenshot_window" => screenshot_window(state, args),
        other => json!({"ok": false, "detail": format!("unknown tool '{other}'")}),
    }
}

/// Handle one parsed JSON-RPC request/notification. Returns Some(response)
/// for requests, None for notifications and malformed input that can't be
/// answered.
fn handle_message(msg: Value, state: &Shared) -> Option<Value> {
    let method = msg.get("method").and_then(Value::as_str)?;
    let id = msg.get("id").cloned();
    let is_request = id.is_some();
    let params = msg.get("params").cloned().unwrap_or(Value::Null);

    let result = match method {
        "initialize" => {
            let requested = params
                .get("protocolVersion")
                .and_then(Value::as_str)
                .unwrap_or(PROTOCOL_VERSION);
            // Echo the client's version if we recognise it, else ours.
            let version = match requested {
                "2025-11-25" | "2025-06-18" | "2025-03-26" | "2024-11-05" => requested,
                _ => PROTOCOL_VERSION,
            };
            json!({
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "desktop-mcp",
                    "version": env!("CARGO_PKG_VERSION"),
                },
            })
        }
        "ping" => json!({}),
        "tools/list" => json!({"tools": tools_list()}),
        "tools/call" => {
            let name = params
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or_default();
            let args = params.get("arguments").cloned().unwrap_or(json!({}));
            let out = call_tool(state, name, &args);
            let text = serde_json::to_string_pretty(&out).unwrap_or_else(|_| out.to_string());
            let is_error = out.get("ok").and_then(Value::as_bool) == Some(false);
            json!({
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            })
        }
        // Notifications we don't care about (initialized, cancellation, ...).
        _ if !is_request => return None,
        _ => {
            return Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": {"code": -32601, "message": format!("unknown method '{method}'")},
            }));
        }
    };

    Some(json!({"jsonrpc": "2.0", "id": id, "result": result}))
}

async fn mcp_loop(state: Shared) {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

    let mut lines = BufReader::new(tokio::io::stdin()).lines();
    let mut stdout = tokio::io::stdout();

    while let Ok(Some(line)) = lines.next_line().await {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let response = match serde_json::from_str::<Value>(line) {
            Ok(msg) => handle_message(msg, &state),
            Err(e) => {
                eprintln!("desktop-mcp: unparseable JSON-RPC line: {e}");
                Some(json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": {"code": -32700, "message": "parse error"},
                }))
            }
        };
        if let Some(resp) = response {
            let mut out = serde_json::to_string(&resp).expect("serialize response");
            out.push('\n');
            if stdout.write_all(out.as_bytes()).await.is_err() {
                break; // client went away
            }
            if stdout.flush().await.is_err() {
                break;
            }
        }
    }
    eprintln!("desktop-mcp: stdin closed, shutting down");
}

// ---------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------

#[tokio::main]
async fn main() {
    let state: Shared = Arc::new(Mutex::new(BridgeState::default()));

    let dbus_state = Arc::clone(&state);
    let dbus_handle = tokio::spawn(async move {
        if let Err(e) = run_dbus(dbus_state).await {
            // Not fatal: the MCP side still serves list_windows etc. and can
            // report that no KWin state has arrived.
            eprintln!("desktop-mcp: D-Bus service failed: {e}");
        }
    });

    mcp_loop(state).await;
    dbus_handle.abort();
}