import { spawn } from "node:child_process";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { loadNotifyConfig } from "./config.ts";

/**
 * llamora-notify — desktop notification + terminal progress for the pi agent.
 *
 * The ConEmu OSC 9;4 bar tracks **context-window usage**, not "work done":
 *
 *   - `session_start`: set the bar to the indeterminate state (OSC 9;4
 *     state 3) — a fresh session is starting up, not sitting at a known
 *     usage. Fires for startup/reload/new/resume/fork (the same re-init
 *     moment pi-caffeinate hooks), so every session replacement clears the
 *     outgoing session's bar.
 *   - `message_start`: live tracking. Fires for every message (system,
 *     user, assistant, toolResult), so the bar moves as the conversation
 *     grows instead of only when the agent goes idle. The read at message
 *     start includes everything persisted so far — the incoming message
 *     itself is not persisted yet — so the bar shows the context the message
 *     is about to be processed against. Consecutive identical percents are
 *     harmless (Konsole just redraws); no dedupe state is kept.
 *   - `agent_settled`: the agent finished its run and is idle — no retry,
 *     compaction, or queued continuation will run. On a clean finish:
 *     "Pi agent finished" notification + bar set to 100% (the done state),
 *     which auto-clears after 30 seconds if the session stays quiet (any
 *     further progress emission cancels the auto-clear). On an abort (e.g.
 *     Escape): silent — just clear the bar, since an abort is the user's own
 *     action and not worth a ping.
 *   - `session_shutdown`: the session is ending (or being replaced). No
 *     notification — quitting is the user's own action — but the bar is
 *     cleared so it never outlives the session.
 *
 * Context percent comes from pi's `ctx.getContextUsage()` (real provider
 * usage from the last assistant message when available, else a chars/4
 * estimate). It is `null` right after a compaction and `undefined` with no
 * model/context window; in either case the bar switches to the
 * indeterminate state rather than showing a wrong number, and the next
 * message with valid usage corrects it.
 *
 * The OSC 9;4 sequences mirror llamora-delegate/progress.ts: emitted on
 * stderr, gated on stderr being a TTY (piped stderr never sees raw escapes),
 * best-effort.
 *
 * The bar is mutually exclusive with pi's own built-in progress
 * (terminal.showTerminalProgress): when that setting is on, pi's emitter
 * owns the bar and this extension's OSC writes stay silent. Notifications
 * keep firing regardless — they have no built-in counterpart. The setting
 * is re-read via pi.getSettings() on every emission, so a settings-UI
 * toggle takes effect immediately (pi's own emitter is gated the same
 * per-event way).
 *
 * Per-installation configuration lives in `llamora-notify.json` in the agent
 * directory (see config.ts): two independent booleans — `notifications`
 * (desktop pings) and `progress` (the OSC 9;4 bar) — both default true.
 * The file is seeded as an empty `{}` on first load so the toggles are
 * discoverable without pinning defaults, and is read once at extension load
 * (apply changes with /reload or a new session). A disabled feature
 * registers nothing for itself at all.
 *
 * Delegate child sessions (`PI_DELEGATE_DEPTH > 0`, set by llamora-delegate's
 * spawn.ts) stay silent: the delegate parent fires its own batch notification,
 * and a ping per subagent run would be noise.
 *
 * notify-send and the progress writes are best-effort throughout: decorative,
 * never load-bearing, and every failure mode is swallowed (same contract as
 * llamora-delegate's notify.ts / progress.ts).
 */

/** Fire-and-forget desktop notification; swallows every failure mode. */
function notifyDesktop(title: string, body: string): void {
    try {
        const child = spawn("notify-send", ["-a", "Llamora", title, body], {
            stdio: "ignore",
            detached: true,
        });
        child.on("error", () => {
            // notify-send not installed, or the exec failed: ignore.
        });
        child.unref();
    } catch {
        // A decorative notification must never break the session.
    }
}

/**
 * Compact token-count formatting, mirroring pi's status bar (`formatTokens`
 * in the interactive footer): 999, 1.2k, 34k, 1.2M, 34M.
 */
function formatTokens(count: number): string {
    if (count < 1000) return count.toString();
    if (count < 10000) return `${(count / 1000).toFixed(1)}k`;
    if (count < 1000000) return `${Math.round(count / 1000)}k`;
    if (count < 10000000) return `${(count / 1000000).toFixed(1)}M`;
    return `${Math.round(count / 1000000)}M`;
}

/** Compact duration: 45s, 3m 05s, 1h 05m. */
function formatDuration(ms: number): string {
    const totalSeconds = Math.max(0, Math.round(ms / 1000));
    if (totalSeconds < 60) return `${totalSeconds}s`;
    const minutes = Math.floor(totalSeconds / 60);
    if (minutes < 60) return `${minutes}m ${String(totalSeconds % 60).padStart(2, "0")}s`;
    const hours = Math.floor(minutes / 60);
    return `${hours}h ${String(minutes % 60).padStart(2, "0")}m`;
}

/** Replace a leading $HOME with ~ (same idea as pi's footer cwd display). */
function shortenHome(path: string): string {
    const home = process.env.HOME;
    if (!home || path !== home && !path.startsWith(home + "/")) return path;
    return path === home ? "~" : "~" + path.slice(home.length);
}

/**
 * The KDE AI Chat widget runs pi inside per-chat workspace dirs under
 * ~/.local/share/kdeaichat/pi-workspaces/. Their s-<timestamp>-<random>
 * names mean nothing to a human, so label them "KDE AI Chat" instead of
 * showing the path; every other cwd falls back to the ~-shortened path.
 */
function formatCwdLabel(cwd: string): string {
    const home = process.env.HOME;
    if (home) {
        const base = home + "/.local/share/kdeaichat/pi-workspaces";
        if (cwd === base || cwd.startsWith(base + "/")) return "KDE AI Chat";
    }
    return shortenHome(cwd);
}

/**
 * The text of the most recent assistant message that has any — the final
 * response the agent gave. Scans the session entries backwards (the settle
 * event itself carries no message data), skipping thinking/toolCall parts.
 * Best-effort: undefined when nothing is found or the scan fails.
 */
function getFinalAssistantText(ctx: ExtensionContext): string | undefined {
    try {
        const entries = ctx.sessionManager.getEntries();
        for (let i = entries.length - 1; i >= 0; i--) {
            const entry = entries[i];
            if (entry.type !== "message") continue;
            const message = entry.message;
            if (message.role !== "assistant") continue;
            const text = message.content
                .filter((part) => part.type === "text")
                .map((part) => part.text)
                .join("\n")
                .trim();
            if (text) return text;
        }
    } catch {
        // Decorative; the notification fires without the response text.
    }
    return undefined;
}

/**
 * Cap the response text so a long reply can't blow up the notification.
 * Cuts near a word boundary when possible and marks the cut with an ellipsis.
 */
function truncateForNotification(text: string, maxChars = 500): string {
    if (text.length <= maxChars) return text;
    const cut = text.slice(0, maxChars);
    const lastSpace = cut.lastIndexOf(" ");
    const trimmed = (lastSpace > maxChars * 0.7 ? cut.slice(0, lastSpace) : cut).trimEnd();
    return `${trimmed}…`;
}

/**
 * Notification body stats: token totals and session duration.
 *
 * Token totals use the exact same scan as pi's status bar (the interactive
 * footer sums `usage` entries, assistant messages, toolResult usage, and
 * branch_summary/compaction usage across ALL session entries), so the numbers
 * match what the user sees in the TUI. Zero parts are omitted, like the
 * footer does. Session duration is wall-clock from the session header's
 * timestamp to now.
 *
 * Everything is best-effort: any failure degrades to just the cwd line —
 * the notification itself is decorative and must never break the session.
 */
function buildNotificationBody(ctx: ExtensionContext): string {
    const lines = [formatCwdLabel(ctx.cwd)];
    try {
        let input = 0;
        let output = 0;
        let cacheRead = 0;
        let cacheWrite = 0;
        for (const entry of ctx.sessionManager.getEntries()) {
            const usage =
                entry.type === "usage"
                    ? entry.usage
                    : entry.type === "message" &&
                        (entry.message.role === "assistant" ||
                            (entry.message.role === "toolResult" && entry.message.usage))
                      ? entry.message.usage
                      : (entry.type === "branch_summary" || entry.type === "compaction") && entry.usage
                        ? entry.usage
                        : undefined;
            if (!usage) continue;
            input += usage.input ?? 0;
            output += usage.output ?? 0;
            cacheRead += usage.cacheRead ?? 0;
            cacheWrite += usage.cacheWrite ?? 0;
        }
        const tokenParts: string[] = [];
        if (input) tokenParts.push(`↑${formatTokens(input)}`);
        if (output) tokenParts.push(`↓${formatTokens(output)}`);
        if (cacheRead) tokenParts.push(`R${formatTokens(cacheRead)}`);
        if (cacheWrite) tokenParts.push(`W${formatTokens(cacheWrite)}`);

        const header = ctx.sessionManager.getHeader();
        const startMs = header ? Date.parse(header.timestamp) : NaN;
        const durationMs = Number.isNaN(startMs) ? undefined : Date.now() - startMs;

        const statsParts = [...tokenParts];
        if (durationMs !== undefined) statsParts.push(formatDuration(durationMs));
        if (statsParts.length > 0) lines.push(statsParts.join(" "));
    } catch {
        // Stats are decorative; the cwd line alone is fine.
    }
    const responseText = getFinalAssistantText(ctx);
    if (responseText) lines.push("", truncateForNotification(responseText));
    return lines.join("\n");
}

const BEL = "\x07";

/**
 * True when pi's own built-in OSC 9;4 progress is enabled
 * (terminal.showTerminalProgress; global + project settings merged by
 * getSettings()). When it is, pi's emitter owns the bar and this extension
 * stays silent — the two features are mutually exclusive so they never
 * fight over the terminal. Unreadable settings fail open (assume pi's bar
 * is off, keep ours): a transient read glitch shouldn't kill the feature.
 */
function piOwnsProgressBar(pi: ExtensionAPI): boolean {
    try {
        return pi.getSettings().terminal?.showTerminalProgress === true;
    } catch {
        return false;
    }
}

/**
 * ConEmu/Konsole OSC 9;4 progress reporting on stderr — same codes and
 * contract as llamora-delegate/progress.ts: only written when pi's built-in
 * progress is off and stderr is a TTY, every write best-effort.
 * state: 0 = clear, 1 = normal (with progress 0-100).
 */
function emitProgress(pi: ExtensionAPI, state: number, progress?: number): void {
    // Any progress emission means the session is active again: cancel the
    // pending auto-clear from a previous done (before the gating below —
    // even a suppressed emission counts as activity).
    cancelDoneClear();
    try {
        if (piOwnsProgressBar(pi)) return;
        if (!process.stderr.isTTY) return;
        const seq =
            progress === undefined
                ? `\x1b]9;4;${state}${BEL}`
                : `\x1b]9;4;${state};${Math.max(0, Math.min(100, Math.round(progress)))}${BEL}`;
        process.stderr.write(seq);
    } catch {
        // Decorative only; never fail the session over it.
    }
}

function emitIndeterminate(pi: ExtensionAPI): void {
    // does NOT work in konsole
    //emitProgress(pi, 3);
}

/**
 * Pending auto-clear after a done: the bar sits at 100% for 30 seconds so a
 * finished run reads as visibly "done", then clears itself if the session
 * stays quiet. Any progress emission cancels it (see emitProgress) — the
 * session being active again means the bar has live work to show. Unref'd so
 * a pending timer never keeps a `pi -p` process alive.
 */
let doneClearTimer: NodeJS.Timeout | null = null;

function cancelDoneClear(): void {
    if (doneClearTimer !== null) {
        clearTimeout(doneClearTimer);
        doneClearTimer = null;
    }
}

function emitDone(pi: ExtensionAPI): void {
    emitProgress(pi, 1, 100);
    cancelDoneClear();
    doneClearTimer = setTimeout(() => {
        doneClearTimer = null;
        emitClear(pi);
    }, 30_000);
    doneClearTimer.unref();
}

function emitClear(pi: ExtensionAPI): void {
    emitProgress(pi, 0);
}

/**
 * Emit the current context-usage percent, holding the bar's last value while
 * usage is momentarily unknown: `percent === null` right after a compaction
 * (until the next assistant reply), `undefined` with no model/context window.
 * A stale bar beats a cleared or wrong one; the next message corrects it.
 */
function emitContextPercent(pi: ExtensionAPI, ctx: ExtensionContext): void {
    const percent = ctx.getContextUsage()?.percent;
    if (percent === null || percent === undefined) {
        emitIndeterminate(pi);
        return;
    }
    emitProgress(pi, 1, percent);
}

export default function llamoraNotify(pi: ExtensionAPI) {
    const config = loadNotifyConfig();

    // Live context tracking: every message (system, user, assistant,
    // toolResult) updates the bar as the conversation grows. The read
    // includes everything persisted so far; the incoming message is not
    // persisted yet, so the bar shows the context the message is about to be
    // processed against. Registered before the delegate-depth guard so live
    // tracking continues in children too; skipped entirely when the progress
    // feature is disabled.
    if (config.progress) {
        pi.on("message_start", (_event, ctx) => {
            emitContextPercent(pi, ctx);
        });
    }

    // Delegate children are silent — the delegate parent notifies on batch
    // completion, so per-subagent pings would just be noise.
    if (Number(process.env.PI_DELEGATE_DEPTH ?? "0") > 0) {
        return;
    }

    // A fresh session. Fires on startup/reload/new/resume/fork,
    // so every session replacement starts clean
    // (same re-init moment pi-caffeinate hooks).
    if (config.progress) {
        pi.on("session_start", () => {
            emitClear(pi);
        });
    }

    // The agent stopped working and is idle. A clean finish is the "come
    // back" ping: notify and set the bar to the exact final context usage
    // (by settle time the last assistant message is persisted too, unlike the
    // message_start reads). An abort (e.g. Escape) is the user's own action —
    // no ping, just clear the bar so no stale indicator survives.
    pi.on("agent_settled", (event, ctx) => {
        if (event.aborted) {
            if (config.progress) emitClear(pi);
            return;
        }
        if (config.notifications) notifyDesktop("Pi agent finished", buildNotificationBody(ctx));
        if (config.progress) emitDone(pi);
    });

    // The session is ending or being replaced. No notification (quitting is
    // the user's own action), but clear the progress bar so it never outlives
    // the session. Every reason counts: reload/new/resume/fork replace the
    // session too, and the outgoing session's bar is stale in those cases as
    // well (session_start on the new session resets it to 0% anyway).
    if (config.progress) {
        pi.on("session_shutdown", () => {
            emitClear(pi);
        });
    }
}
