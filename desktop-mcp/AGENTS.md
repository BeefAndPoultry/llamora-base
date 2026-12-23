# AGENTS.md — desktop-mcp

Working notes for `desktop-mcp`, the **daemon half** of the Llamora KWin
bridge ([issue #49](https://github.com/BeefAndPoultry/fedora-agentic/issues/49)).
Read alongside [`plugins/kwin-bridge/README.md`](../plugins/kwin-bridge/README.md)
(the KWin-side half) and the root [`AGENTS.md`](../AGENTS.md).

## What this is

A single-binary Rust **stdio MCP server** that also owns the session D-Bus
service the `kwin-bridge` KWin script talks to. Any MCP client (pi, …) spawns
it, speaks JSON-RPC over its stdin/stdout, and gets seven window tools; on the
other side it serialises Plasma window state to and from KWin over D-Bus.

It is **not yet packaged** in the `llamora-base` RPM and is **not git-tracked
yet** — it's a per-session stdio server spawned by the client, and packaging it
(as a systemd service / RPM) plus committing it are both still open per issue
#49.

## The two halves

| Half          | Where                        | Role |
| ------------- | ---------------------------- | ---- |
| `kwin-bridge` | `plugins/kwin-bridge/` (KWin script) | Runs inside KWin; pushes window state, polls for commands. |
| `desktop-mcp` | this crate                   | Owns the D-Bus service, speaks MCP, queues commands. |

They meet at session D-Bus service `org.fedora.Agentic.KWin` (path
`/org/fedora/Agentic/KWin`, interface `org.fedora.Agentic.KWin`). The script is
inert until this daemon owns that name — every D-Bus call in `main.js` is
wrapped in `try/catch` so a missing peer never floods KWin's log.

## Build

Rust via rustup (no cargo RPM on this box): `~/.cargo/bin/cargo`.

```bash
cd desktop-mcp
~/.cargo/bin/cargo build --release      # -> target/release/desktop-mcp
```

Release profile strips the binary (~3.2 MB). Deps: `zbus` (session D-Bus),
`tokio` (async runtime), `serde`/`serde_json`. No `rust-toolchain` pin;
`Cargo.lock` is committed.

## Run

Spawn it as an MCP server over stdio — one process per MCP client session:

```bash
target/release/desktop-mcp
```

It does **not** daemonise and does **not** need root. It:

- registers `org.fedora.Agentic.KWin` on the **session** bus. `request_name`
  uses default flags, so it **fails loudly if a stale daemon already owns the
  name** — never run two at once (`pkill -x desktop-mcp` first).
- serves MCP on stdin/stdout.
- logs to **stderr only** (stdout is reserved for JSON-RPC — see gotchas).

For actions to land, the `kwin-bridge` KWin script must also be installed,
enabled in `kwinrc`, and loaded in the running KWin session (see
`plugins/kwin-bridge/README.md` and `scripts/install-kwin-bridge.sh`).

## Testing end-to-end

Needs: a live KDE session, `kwin-bridge` enabled + loaded, and this daemon
running. Quick probe is a minimal MCP client (`initialize` → `tools/call`);
a fuller action test (focus/move/minimize/maximize + a geometry assertion)
lives in `/tmp/test-mcp.py` (regenerate as needed). Watch the daemon's stderr
for `state updated (N window(s))` and `delivered command {…}` to confirm the
loop. Window ids are `pid-internalId` strings from `workspace.windowList()`.

## D-Bus protocol (contract with kwin-bridge)

| Direction       | Method                  | Meaning |
| --------------- | ----------------------- | ------- |
| KWin → daemon   | `UpdateState(string)`   | JSON window snapshot; pushed on every workspace signal and once at startup. |
| daemon → KWin   | `GetCommand() -> string`| Script polls every 100 ms. Returns one queued action JSON, `""` when idle, or `__refresh__`. |

`__refresh__` is returned while no `UpdateState` has been seen yet, so an early
`list_windows` isn't empty before the first window event.

## MCP tools

`list_windows`, `get_active_window`, `focus_window`, `move_window`,
`minimize_window`, `maximize_window`, `screenshot_window`. All return
`{ok, …}`; `ok:false` sets MCP `isError`. The action tools queue the command and
**wait up to 2 s** for KWin to consume it (via the `consumed` counter), so the
client learns whether the action actually landed rather than just being queued.

`screenshot_window` focuses the target (waits until KWin reports it active),
then runs Spectacle headlessly (`spectacle -b -n -a -o <path>`) and writes the
PNG to `/tmp/llamora-screenshots/<app>-<ts>.png` (or a caller-supplied `path`).
It returns the **file path**, not the image bytes — the client reads the PNG
back from disk (pi's `read` tool renders it). Spectacle's `-r` region mode is
interactive-only, so focus-then-capture-active is the reliable headless path.

## Architecture notes

- One `Arc<Mutex<BridgeState>>` is shared between two tasks: the D-Bus service
  (`run_dbus`, spawned) and the MCP stdio loop (`mcp_loop`, main). The D-Bus
  side pushes state + pops commands; the MCP side reads state + queues actions.
- `dispatch_action` blocks the MCP handler up to `CONSUME_TIMEOUT` (2 s),
  polling the `consumed` counter every 50 ms. The command queue is FIFO, capped
  at `MAX_QUEUE` (64; oldest dropped).
- A D-Bus registration failure is **non-fatal**: the MCP side keeps serving and
  `list_windows` reports "no state received from KWin yet".
- `initialize` echoes the client's `protocolVersion` if it's one of the
  recognised ones, else the built-in `2024-11-05`.

## Gotchas / open questions

- **stdout is JSON-RPC only.** Any `println!`/`print!` to stdout corrupts the
  MCP stream. Log to stderr (`eprintln!`).
- **Window id ≠ app_id.** `app_id` is e.g. `org.kde.konsole`; the id passed to
  the action tools is the `pid-internalId` string from `list_windows`.
- **Polling vs. event-driven is still open** (#49). Phase 1 is the script
  *pulling* `GetCommand()` on a 100 ms timer; switching to D-Bus signals pushed
  by the daemon is the unresolved design question.
- **Not packaged.** The `llamora-base` spec does not reference this crate;
  shipping it (binary path + systemd unit) is open work.
- **`target/` is huge (~700 MB), not gitignored, and not excluded by
  `build-and-install.sh`.** Committing `desktop-mcp/` as-is would drag `target/`
  into git *and* into the `llamora-base` source tarball. Add
  `desktop-mcp/target/` to `.gitignore` (and a `--exclude` in the build script)
  before the first commit.