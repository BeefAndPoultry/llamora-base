// KWin bridge for Llamora (issue #4, Phase 1 — KWin side only).
//
// Runs inside the KWin scripting environment. It serialises window state via
// the `workspace` API and pushes snapshots to the desktop-mcp Rust daemon over
// session D-Bus, while polling that daemon for pending window actions to run.
//
// NOTE: this script is inert until two things are true:
//   1. it is installed + enabled (see /usr/local/libexec/install-kwin-bridge.sh), and
//   2. the desktop-mcp daemon owns the org.llamora.Agentic.KWin D-Bus service.
// Until the daemon exists every callDBus() is wrapped in try/catch below so a
// missing peer merely logs to stderr instead of spamming KWin's log every 100 ms.

const DBUS_SERVICE = "org.llamora.Agentic.KWin";
const DBUS_PATH = "/org/llamora/Agentic/KWin";
const DBUS_IFACE = "org.llamora.Agentic.KWin";

function serializeWindow(win) {
    if (!win) return null;

    // Combine pid and internalId for a stable unique identifier so the agent
    // never acts on a window that has since changed identity or closed.
    const stableId = `${win.pid}-${win.internalId}`;

    // desktop number: -1 means "all desktops" in KWin.
    let desktop = -1;
    if (win.desktops && win.desktops.length > 0) {
        desktop = win.desktops[0].x11DesktopNumber;
    }

    return {
        id: stableId,
        title: win.caption || "",
        app_id: win.resourceClass || "",
        desktop: desktop,
        geometry: {
            x: Math.round(win.frameGeometry.x),
            y: Math.round(win.frameGeometry.y),
            width: Math.round(win.frameGeometry.width),
            height: Math.round(win.frameGeometry.height)
        }
    };
}

// Push a state snapshot to the daemon. Never throws: if the daemon is not
// running (Phase 1 ships this script before the Rust daemon) we log once and
// keep going instead of flooding KWin's log.
var DEBUG = true;
var dbgCount = 0;
function dbg(msg) {
    if (DEBUG && dbgCount < 60) { dbgCount++; print("kwin-bridge[dbg]: " + msg); }
}
function pushState(payload) {
    try {
        callDBus(
            DBUS_SERVICE,
            DBUS_PATH,
            DBUS_IFACE,
            "UpdateState",
            payload
        );
        dbg("UpdateState OK (" + payload.length + " bytes)");
    } catch (e) {
        dbg("UpdateState FAILED: " + e);
    }
}

function syncStateToDaemon() {
    let windows = [];
    try {
        windows = workspace.windowList()
            // Exclude panels, tooltips and the desktop background.
            .filter(function (w) { return w.normalWindow; })
            .map(serializeWindow);
    } catch (e) {
        print("kwin-bridge: windowList failed (" + e + ")");
    }

    let active = null;
    try {
        active = workspace.activeWindow ? serializeWindow(workspace.activeWindow) : null;
    } catch (e) {
        print("kwin-bridge: activeWindow read failed (" + e + ")");
    }

    pushState(JSON.stringify({ windows: windows, active: active }));
}

function executeAction(actionJson) {
    if (!actionJson) return;
    let cmd;
    try {
        cmd = JSON.parse(actionJson);
    } catch (e) {
        print("kwin-bridge: ignoring malformed command " + actionJson);
        return;
    }
    if (!cmd || typeof cmd.window_id === "undefined") return;

    let target = null;
    try {
        target = workspace.windowList().find(function (w) {
            return (w.pid + "-" + w.internalId) === cmd.window_id;
        });
    } catch (e) {
        print("kwin-bridge: window lookup failed (" + e + ")");
    }
    if (!target) {
        print("kwin-bridge: no window matching id " + cmd.window_id);
        return;
    }

    try {
        switch (cmd.action) {
            case "focus":
                workspace.activeWindow = target;
                break;
            case "move":
                target.frameGeometry = {
                    x: cmd.x,
                    y: cmd.y,
                    width: target.frameGeometry.width,
                    height: target.frameGeometry.height
                };
                break;
            case "minimize":
                target.minimized = true;
                break;
            case "maximize":
                target.setMaximize(true, true);
                break;
            default:
                print("kwin-bridge: unknown action '" + cmd.action + "'");
        }
    } catch (e) {
        print("kwin-bridge: action '" + cmd.action + "' failed (" + e + ")");
    }

    syncStateToDaemon();
}

// --- Daemon-presence probe --------------------------------------------------
// desktop-mcp only owns org.llamora.Agentic.KWin while it runs (it is a
// per-session stdio MCP server, not a system service). KWin's callDBus logs a
// qWarning for EVERY failed async D-Bus call, so unconditionally polling
// GetCommand would flood the journal whenever the daemon is absent. Instead we
// probe the session bus itself with org.freedesktop.DBus.NameHasOwner — the bus
// is always up, so this probe never errors — and only poll GetCommand once the
// daemon actually owns the name.
var daemonPresent = false;
var probeTimer = new QTimer();
probeTimer.interval = 750;
probeTimer.timeout.connect(function () {
    try {
        callDBus("org.freedesktop.DBus", "/org/freedesktop/DBus",
                 "org.freedesktop.DBus", "NameHasOwner", DBUS_SERVICE,
                 function (owned) {
            var arrived = owned && !daemonPresent;
            daemonPresent = !!owned;
            // Daemon just appeared: push a fresh state snapshot right away so
            // list_windows works without waiting for the next GetCommand poll.
            if (arrived) syncStateToDaemon();
        });
    } catch (e) {
        // Session bus not reachable yet (very early boot) — retry next tick.
    }
});
probeTimer.start();

// --- Command poll -----------------------------------------------------------
// 100 ms GetCommand poll, but ONLY while the daemon owns the name, so failed
// polls (and their KWin log warnings) never happen when it is absent.
//
// KWin's callDBus is callback-based: the last callable argument is the reply
// handler, invoked with the method's return values on success and NOT invoked
// on error. GetCommand returns a single string, delivered here as `cmd`.
var pollTimer = new QTimer();
pollTimer.interval = 100;
var pollCount = 0;
pollTimer.timeout.connect(function () {
    if (!daemonPresent) return;
    pollCount++;
    callDBus(DBUS_SERVICE, DBUS_PATH, DBUS_IFACE, "GetCommand",
             function (cmd) {
                 if (pollCount % 50 === 0) dbg("GetCommand OK -> " + JSON.stringify(cmd));
                 if (!cmd) return; // idle ("" return)
                 if (cmd === "__refresh__") {
                     // Daemon has never seen a state push — send a fresh one.
                     syncStateToDaemon();
                     return;
                 }
                 executeAction(cmd);
             });
});
pollTimer.start();

// Hook workspace signals for real-time state updates.
try {
    workspace.windowAdded.connect(syncStateToDaemon);
    workspace.windowRemoved.connect(syncStateToDaemon);
    workspace.windowActivated.connect(syncStateToDaemon);
} catch (e) {
    print("kwin-bridge: signal hooking failed (" + e + ")");
}

syncStateToDaemon();
dbg("script loaded, signals hooked, timer started");
