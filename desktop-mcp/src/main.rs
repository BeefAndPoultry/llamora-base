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
//
// Modes (selected by argv):
//   desktop-mcp                  stdio MCP server (default; D-Bus + JSON-RPC)
//   desktop-mcp --daemon         D-Bus service only, no stdio — for running
//                                in the background / as a service
//   desktop-mcp <command> ...    CLI: thin session-D-Bus client of a running
//                                daemon (list-windows, focus, screenshot, ...)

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

    /// Twin of the MCP `tools/call` path, for local/CLI clients: invoke any
    /// tool by name with a JSON arguments object; returns the same
    /// `{ok, ...}` JSON. zbus runs each method call in its own task, and the
    /// tool itself runs on the blocking pool, so a slow call (screenshot_window
    /// waits up to ~2.5 s) never holds up the KWin script's 100 ms GetCommand
    /// polling on this connection.
    async fn call_tool(&self, name: &str, args: &str) -> String {
        let state = Arc::clone(&self.state);
        let name = name.to_string();
        let parsed: Value = match serde_json::from_str(args) {
            Ok(v) => v,
            Err(e) => {
                return json!({"ok": false, "detail": format!("CallTool: arguments must be a JSON object: {e}")}).to_string()
            }
        };
        if !parsed.is_object() {
            return json!({"ok": false, "detail": "CallTool: arguments must be a JSON object"}).to_string();
        }
        let out = tokio::task::spawn_blocking(move || call_tool(&state, &name, &parsed))
            .await
            .unwrap_or_else(|e| {
                json!({"ok": false, "detail": format!("internal task failure: {e}")})
            });
        out.to_string()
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

/// Session-D-Bus client proxy used by CLI mode to invoke tools on a running
/// daemon (`CallTool` is the D-Bus twin of the MCP `tools/call`).
#[zbus::proxy(
    interface = "org.fedora.Agentic.KWin",
    default_service = "org.fedora.Agentic.KWin",
    default_path = "/org/fedora/Agentic/KWin"
)]
trait BridgeClient {
    async fn call_tool(&self, name: &str, args: &str) -> zbus::Result<String>;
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
// CLI mode — thin session-D-Bus client of a running daemon (no MCP, no
// direct KWin access: everything goes through the daemon's CallTool method)
// ---------------------------------------------------------------------------

const CLI_USAGE: &str = "\
desktop-mcp — Llamora window-control daemon, MCP server, and CLI (issue #49)

Modes:
  desktop-mcp                 Run as a stdio MCP server (default). Requires a
                              session D-Bus; also serves org.fedora.Agentic.KWin.
  desktop-mcp --daemon        Run only the D-Bus service (no stdio), e.g. for
                              background/service use. Exits if the name is taken.
  desktop-mcp <command> ...   CLI mode: control windows via a running daemon.
                              The daemon must already be running (as --daemon or
                              as an MCP server); start one with:
                                desktop-mcp --daemon &

Commands (CLI mode):
  list-windows, ls            List all windows; the active one is marked '*'.
  active, get-active          Show the active/focused window.
  focus <window_id>           Focus/raise a window.
  move <window_id> <x> <y>    Move a window to screen coordinates.
  minimize <window_id>        Minimize a window.
  maximize <window_id>        Maximize a window.
  screenshot <window_id>      Capture a window to PNG (focuses it first).

Screenshot options:
  --path <file>               Output .png path
                              (default: /tmp/llamora-screenshots/<app>-<ts>.png)
  --no-decorations            Exclude window decorations from the capture.
  --no-shadow                 Exclude the window drop shadow.
  --delay-ms <n>              Delay before capturing, in milliseconds.

Global options:
  --json                      Print the raw JSON result instead of formatting.
  -h, --help                  Show this help and exit.
  -V, --version               Show version and exit.

Window ids are the \"pid-internalId\" strings printed by `list-windows`
(e.g. 53369-{21a616bf-...}). Exit codes: 0 ok, 1 tool failure, 2 usage or
daemon unreachable.
";

enum CliCmd {
    ListWindows,
    Active,
    Focus { id: String },
    Move { id: String, x: i64, y: i64 },
    Minimize { id: String },
    Maximize { id: String },
    Screenshot {
        id: String,
        path: Option<String>,
        decorations: Option<bool>,
        shadow: Option<bool>,
        delay_ms: Option<u64>,
    },
}

/// Parse CLI argv into a command. `--json` is accepted anywhere; anything
/// else starting with `-` is a usage error. Err(msg) for usage problems.
fn parse_cli(args: &[String]) -> Result<(CliCmd, bool), String> {
    let mut json_out = false;
    let mut pos: Vec<String> = Vec::new();
    for a in args {
        match a.as_str() {
            "--json" => json_out = true,
            // A `-` flag before the command must be a known global one; once
            // the command is seen, `-` args belong to the subcommand (e.g.
            // `screenshot <id> --path …`) and are pushed for per-command parsing.
            other if other.starts_with('-') && pos.is_empty() => {
                return Err(format!("unknown option '{other}'"));
            }
            _ => pos.push(a.clone()),
        }
    }
    if pos.is_empty() {
        return Err("no command given".into());
    }
    let cmd_name = pos.remove(0);
    let cmd = match cmd_name.as_str() {
        "list-windows" | "ls" => {
            expect_end(&pos)?;
            CliCmd::ListWindows
        }
        "active" | "get-active" => {
            expect_end(&pos)?;
            CliCmd::Active
        }
        "focus" => CliCmd::Focus { id: one_id(&pos)? },
        "minimize" => CliCmd::Minimize { id: one_id(&pos)? },
        "maximize" => CliCmd::Maximize { id: one_id(&pos)? },
        "move" => {
            if pos.len() != 3 {
                return Err("usage: desktop-mcp move <window_id> <x> <y>".into());
            }
            let x = pos[1]
                .parse::<i64>()
                .map_err(|_| format!("x must be an integer, got '{}'", pos[1]))?;
            let y = pos[2]
                .parse::<i64>()
                .map_err(|_| format!("y must be an integer, got '{}'", pos[2]))?;
            CliCmd::Move { id: pos[0].clone(), x, y }
        }
        "screenshot" => {
            if pos.is_empty() {
                return Err(
                    "usage: desktop-mcp screenshot <window_id> [--path <file>] \\
                     [--no-decorations] [--no-shadow] [--delay-ms <n>]"
                        .into(),
                );
            }
            let id = pos.remove(0);
            let mut path = None;
            let mut decorations = None;
            let mut shadow = None;
            let mut delay_ms = None;
            let mut i = 0;
            while i < pos.len() {
                match pos[i].as_str() {
                    "--path" => {
                        i += 1;
                        if i >= pos.len() {
                            return Err("--path needs a value".into());
                        }
                        path = Some(pos[i].clone());
                    }
                    "--no-decorations" => decorations = Some(false),
                    "--no-shadow" => shadow = Some(false),
                    "--delay-ms" => {
                        i += 1;
                        if i >= pos.len() {
                            return Err("--delay-ms needs a value".into());
                        }
                        delay_ms = Some(
                            pos[i]
                                .parse::<u64>()
                                .map_err(|_| {
                                    format!("--delay-ms must be an integer, got '{}'", pos[i])
                                })?,
                        );
                    }
                    other => return Err(format!("unknown screenshot option '{other}'")),
                }
                i += 1;
            }
            CliCmd::Screenshot { id, path, decorations, shadow, delay_ms }
        }
        other => return Err(format!("unknown command '{other}'")),
    };
    Ok((cmd, json_out))
}

fn expect_end(pos: &[String]) -> Result<(), String> {
    if pos.is_empty() {
        Ok(())
    } else {
        Err(format!("unexpected extra argument '{}'", pos[0]))
    }
}

fn one_id(pos: &[String]) -> Result<String, String> {
    if pos.len() != 1 {
        return Err("expected exactly one <window_id> argument".into());
    }
    Ok(pos[0].clone())
}

/// Map a CLI command to (tool name, JSON arguments).
fn cmd_to_call(cmd: &CliCmd) -> (&'static str, Value) {
    match cmd {
        CliCmd::ListWindows => ("list_windows", json!({})),
        CliCmd::Active => ("get_active_window", json!({})),
        CliCmd::Focus { id } => ("focus_window", json!({"window_id": id})),
        CliCmd::Minimize { id } => ("minimize_window", json!({"window_id": id})),
        CliCmd::Maximize { id } => ("maximize_window", json!({"window_id": id})),
        CliCmd::Move { id, x, y } => {
            ("move_window", json!({"window_id": id, "x": x, "y": y}))
        }
        CliCmd::Screenshot { id, path, decorations, shadow, delay_ms } => (
            "screenshot_window",
            json!({
                "window_id": id,
                "path": path,
                "decorations": decorations,
                "shadow": shadow,
                "delay_ms": delay_ms,
            }),
        ),
    }
}

async fn cli_run(cmd: CliCmd, json_out: bool) -> i32 {
    let (tool, args) = cmd_to_call(&cmd);
    let args_str = args.to_string();

    let conn = match zbus::Connection::session().await {
        Ok(c) => c,
        Err(e) => {
            eprintln!(
                "desktop-mcp: cannot reach the daemon on session D-Bus ({e}).\n\
                 Start one first:  desktop-mcp --daemon &"
            );
            return 2;
        }
    };
    let proxy = match BridgeClientProxy::new(&conn).await {
        Ok(p) => p,
        Err(e) => {
            eprintln!("desktop-mcp: failed to create the D-Bus proxy: {e}");
            return 2;
        }
    };

    // The daemon may have just started (or restarted): GetCommand returns
    // __refresh__ until KWin pushes state, and tools report "no state
    // received" until then. Retry briefly so the CLI behaves like one
    // blocking call instead of failing on a race with KWin's first push.
    let mut result = Value::Null;
    for attempt in 0..12 {
        match proxy.call_tool(tool, &args_str).await {
            Ok(s) => result = serde_json::from_str(&s).unwrap_or_else(|_| json!({"ok": false, "detail": s})),
            Err(e) => {
                eprintln!("desktop-mcp: CallTool failed: {e}");
                return 2;
            }
        }
        let no_state = result.get("detail").and_then(Value::as_str).unwrap_or("")
            .contains("no state received");
        if !no_state || attempt == 11 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    }

    if result.get("ok").and_then(Value::as_bool) == Some(true) {
        if json_out {
            println!("{}", serde_json::to_string_pretty(&result).unwrap());
            return 0;
        }
        match &cmd {
            CliCmd::ListWindows => print!("{}", format_windows(&result)),
            CliCmd::Active => print!("{}", format_active(&result)),
            CliCmd::Screenshot { .. } => {
                // First line is the output path, so `$(desktop-mcp screenshot ...)` works.
                println!("{}", result["path"].as_str().unwrap_or("?"));
            }
            _ => println!("{}", format_action(&result)),
        }
        0
    } else {
        eprintln!(
            "error: {}",
            result
                .get("detail")
                .and_then(Value::as_str)
                .unwrap_or("unknown tool failure")
        );
        1
    }
}

fn fmt_geometry(w: &Value) -> String {
    let g = &w["geometry"];
    format!(
        "{}x{}+{}+{}",
        g["width"].as_i64().unwrap_or(0),
        g["height"].as_i64().unwrap_or(0),
        g["x"].as_i64().unwrap_or(0),
        g["y"].as_i64().unwrap_or(0)
    )
}

fn format_windows(v: &Value) -> String {
    let Some(windows) = v.get("windows").and_then(Value::as_array) else {
        return "no window list in daemon response\n".to_string();
    };
    if windows.is_empty() {
        return "no windows visible to KWin\n".to_string();
    }
    let active_id = v
        .get("active")
        .and_then(|a| a.get("id"))
        .and_then(Value::as_str);
    let mut out = String::new();
    for w in windows {
        let id = w["id"].as_str().unwrap_or("?");
        let mark = if Some(id) == active_id { '*' } else { ' ' };
        out.push_str(&format!(
            "{mark} {id}  d{}  {}  {}  {}\n",
            w["desktop"].as_i64().unwrap_or(0),
            w["app_id"].as_str().unwrap_or(""),
            fmt_geometry(w),
            w["title"].as_str().unwrap_or("")
        ));
    }
    out.push_str(&format!("({} window(s); '*' = active)\n", windows.len()));
    out
}

fn format_active(v: &Value) -> String {
    match v.get("active").filter(|a| !a.is_null()) {
        Some(a) => {
            let mut out = String::new();
            out.push_str(&format!("id:       {}\n", a["id"].as_str().unwrap_or("?")));
            out.push_str(&format!("title:    {}\n", a["title"].as_str().unwrap_or("")));
            out.push_str(&format!("app_id:   {}\n", a["app_id"].as_str().unwrap_or("")));
            out.push_str(&format!("desktop:  {}\n", a["desktop"].as_i64().unwrap_or(0)));
            out.push_str(&format!("geometry: {}\n", fmt_geometry(a)));
            out
        }
        None => "no active window reported\n".to_string(),
    }
}

fn format_action(v: &Value) -> String {
    let ok = v.get("ok").and_then(Value::as_bool) == Some(true);
    let detail = v.get("detail").and_then(Value::as_str).unwrap_or("");
    format!("{} {detail}\n", if ok { "ok:" } else { "failed:" })
}

// ---------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------

// Multi-thread runtime: the D-Bus `CallTool` handler awaits a blocking-pool
// task (tool dispatch uses std::thread::sleep), and a current-thread runtime
// never resumes that await, so CallTool would hang. With worker threads the
// blocking await completes and KWin's GetCommand polling is never blocked.
#[tokio::main(flavor = "multi_thread", worker_threads = 4)]
async fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();

    match args.first().map(String::as_str) {
        Some("-h") | Some("--help") => {
            print!("{CLI_USAGE}");
            std::process::exit(0);
        }
        Some("-V") | Some("--version") => {
            println!("desktop-mcp {}", env!("CARGO_PKG_VERSION"));
            std::process::exit(0);
        }
        Some("--daemon") | Some("-d") => {
            let state: Shared = Arc::new(Mutex::new(BridgeState::default()));
            if let Err(e) = run_dbus(state).await {
                eprintln!("desktop-mcp: cannot start the D-Bus service: {e}");
                eprintln!("hint: another desktop-mcp may already own {DBUS_SERVICE} (check: busctl --user list | grep KWin)");
                std::process::exit(1);
            }
            // run_dbus only returns if the bus connection dies.
            std::process::exit(0);
        }
        Some(flag) if flag.starts_with('-') => {
            eprintln!("desktop-mcp: unknown option '{flag}'\n\nrun `desktop-mcp --help` for usage.");
            std::process::exit(2);
        }
        _ => {}
    }

    if args.is_empty() {
        // Default: stdio MCP server plus the D-Bus bridge service.
        mcp_server().await;
        return;
    }

    // CLI mode.
    let (cmd, json_out) = match parse_cli(&args) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("desktop-mcp: {e}\n\nrun `desktop-mcp --help` for usage.");
            std::process::exit(2);
        }
    };
    std::process::exit(cli_run(cmd, json_out).await);
}

/// Default mode: stdio MCP server plus the D-Bus bridge service.
async fn mcp_server() {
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