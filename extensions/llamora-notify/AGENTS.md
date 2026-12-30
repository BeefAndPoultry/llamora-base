# AGENTS.md — llamora-notify

A small pi extension that notifies the desktop and drives the terminal
progress bar when the pi agent stops working. Source of truth is this repo;
the RPM packages `extensions/*` into `/etc/skel/.pi/agent/extensions/` and
`pi-config-sync.py` copies the tree into every user's
`~/.pi/agent/extensions/` on every sync — so edit here, never in the live
copy (sync **overwrites** local edits; see `llamora-delegate/AGENTS.md` for
the full picture). Users pick changes up on their next sync.

## What it does

The ConEmu OSC 9;4 bar tracks **context-window usage**, not "work done": a
fresh session starts indeterminate and the bar rises as the conversation
fills the context window, dropping back down after a compaction. A finished
run shows 100% and auto-clears after 30 quiet seconds. Four event hooks:

- **`session_start`** — set the bar to the indeterminate state (OSC 9;4
  state 3): a fresh session is starting up, not sitting at a known usage.
  Fires for startup/reload/new/resume/fork — the same per-session re-init
  moment `@narumitw/pi-caffeinate` hooks — so every session replacement
  starts clean.
- **`message_start`** — live tracking: fires for **every** message (system,
  user, assistant, toolResult), so the bar moves as the conversation grows
  instead of only when the agent goes idle. The read at message start
  includes everything persisted so far — the incoming message itself is not
  persisted yet — so the bar shows the context the message is about to be
  processed against. Consecutive identical percents are harmless (Konsole
  just redraws the same value); no dedupe state is kept.
- **`agent_settled`** — the agent finished its run and is idle (no retry,
  compaction, or queued continuation will run). On a **clean finish**:
  "Pi agent finished" notification + bar set to **100%** (the done state),
  which **auto-clears after 30 seconds** if the session stays quiet (any
  further progress emission cancels the auto-clear — the session being active
  again means the bar has live work to show; the timer is unref'd so a
  pending auto-clear never keeps a `pi -p` process alive). On an **abort**
  (e.g. Escape): silent — just clear the progress bar. An abort is the user's
  own action and not worth a ping.
- **`session_shutdown`** — the session is ending or being replaced. No
  notification (quitting is the user's own action), but the progress bar is
  cleared so it never outlives the session. Cleared for **every** shutdown
  reason, not just `quit`: `reload`/`new`/`resume`/`fork` replace the session
  too, and the outgoing session's bar is stale in those cases as well (the
  new session's `session_start` resets it to 0% anyway).

### Context percent source and the null policy

`ctx.getContextUsage()` (pi's `AgentSession.getContextUsage()`,
`dist/core/agent-session.js`) returns `{tokens, contextWindow, percent}`:
real provider usage from the last assistant message when available, else a
conservative chars/4 estimate of system prompt + messages. Two edge cases,
both handled by switching the bar to the **indeterminate state** (OSC 9;4
state 3) rather than showing a wrong number:

- **`percent === null`** right after a compaction — until an assistant
  replies *after* the compaction with valid usage.
- **`undefined`** when there is no model or `contextWindow <= 0`.

The next `message_start` with valid usage corrects the bar.

The notification body is the session's `cwd` (`$HOME` shortened to `~`,
like pi's footer) so a user with several pi sessions open can tell which
one fired — except inside the KDE AI Chat widget's per-chat workspace dirs
(`~/.local/share/kdeaichat/pi-workspaces/*`), whose opaque
`s-<timestamp>-<random>` names are labeled simply "KDE AI Chat" instead —
then a stats line — token totals (↑in ↓out, plus R/W when
nonzero) summed with the exact same scan pi's status bar uses (`usage`
entries, assistant messages, toolResult usage, branch_summary/compaction
usage across all session entries; zero parts omitted) and the session
duration (wall-clock from the session header's timestamp) — then, after a
blank line, the text of the final assistant response (scanned backwards
through the session entries for the most recent assistant message with
text, thinking/toolCall parts skipped; truncated to 500 chars near a word
boundary with an ellipsis). Everything is best-effort: any failure
degrades gracefully (stats failure drops the stats line; no response text
found drops the third block).

## Terminal progress (OSC 9;4)

The progress writes mirror `llamora-delegate/progress.ts` exactly — same
sequences (`\x1b]9;4;<state>[;<progress>]\x07`, state 0 = clear, 1 = normal
with 0-100), same guards: emitted on **stderr**, only when `process.stderr.isTTY`
(so piped/headless stderr never receives raw escapes), every write best-effort.
The helper is duplicated here rather than imported from llamora-delegate so
each extension stays self-contained (same pattern as this extension already
duplicating `notifyDesktop` instead of importing delegate's `notify.ts`).
Konsole renders the bar natively in its tab bar; the KDE taskmanager picks the
same sequences up.

## Why `agent_settled`, not `agent_end`

One user prompt can produce **several** `agent_start`/`agent_end` pairs:
after `agent_end`, pi's `_handlePostAgentRun()` may auto-retry, run
post-run compaction, or continue with queued messages, each re-entering the
agent loop and emitting `agent_start` again. Updating the bar on `agent_end`
would therefore flicker it mid-prompt. `agent_settled` is emitted in the run
loop's `finally` block — **after** all retries, compactions, and continuations
have run — so it fires exactly once per user prompt, with the final
post-turn context usage already persisted (`getContextUsage()` called there
gives the post-turn value). pi's docs are explicit: `agent_end` is not the
final-idle signal; use `agent_settled`. (The `@narumitw/pi-caffeinate`
reference this extension was modeled on predates `agent_settled` and
approximates the same idea with an `activeTurns` counter hitting 0;
`agent_settled` is the modern equivalent.)

## Delegate children stay silent

llamora-delegate sets `PI_DELEGATE_DEPTH` in every child session it spawns
(see `llamora-delegate/spawn.ts`, `buildChildEnv`). When that is `> 0`, the
extension registers nothing and stays silent: the delegate parent already
fires its own batch-completion notification, and a ping per subagent run would
be noise. If you change how delegate marks child sessions, update the guard
here to match.

## Everything is best-effort

Same contract as `llamora-delegate/notify.ts` / `progress.ts`: the
notification child is spawned detached and unref'd with stdio ignored, every
failure mode (missing binary, exec error, D-Bus hiccup) is swallowed, and the
progress writes are gated on `isTTY` and wrapped. Both are decorative and must
never break a session.

## Testing

- **Headless smoke test:** `pi -p "Reply with exactly the word: ok"` exits 0
  and the extension loads cleanly. To verify the notification fires without
  spamming real notifications, put a fake `notify-send` on `PATH` that appends
  its args to a log, run `PATH=/tmp/.../bin:$PATH pi -p "..."`, and inspect the
  log — expect exactly one call ("Pi agent finished", body = cwd line plus
  a stats line: token totals and session duration; the D-Bus capture route
  `dbus-monitor "interface='org.freedesktop.Notifications'"` works too).
  In headless
  runs stderr is usually not a TTY, so no OSC sequences are emitted (verify
  with `pi -p ... 2>/tmp/err.log` that the log stays clean).
- **Delegate guard:** `PI_DELEGATE_DEPTH=1 pi -p "..."` must produce **no**
  notification.
- **OSC 9;4 emission:** allocate a pty and grep the captured output for
  `\x1b]9;4;`. (`script -qec` is NOT available in this harness's PATH — use
  the verified python one-liner:) `python3 -c 'import pty; pty.spawn(["pi",
  "-p", "Reply with exactly the word: ok"])' >pty.log 2>&1`, then
  `grep -aoP '\x1b\]9;4;[0-9;]*(\x07|\x1b\\)' pty.log | cat -v`. Expect
  six sequences in order: `9;4;3` (session_start — indeterminate),
  `9;4;1;0` (message_start:system — nothing persisted yet),
  `9;4;1;<pct>` (message_start:user), `9;4;1;<pct>` (message_start:assistant
  — the assistant reply is not persisted at its own message_start yet, so it
  repeats the user read), `9;4;1;100` (settle — the done state), and
  `9;4;0` (shutdown clear, which also cancels the pending 30s done auto-clear).
  Exact percents vary with the prompt; the shape and ordering are what to
  check. The auto-clear itself never shows up in headless runs (the session
  ends before 30s); to see it fire, settle a run and wait — the `9;4;0`
  arrives ~30s later with no further messages.
