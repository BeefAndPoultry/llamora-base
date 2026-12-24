import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Text, Box, Spacer, truncateToWidth } from "@earendil-works/pi-tui";
import { Type } from "@sinclair/typebox";
import { spawn } from "node:child_process";
import { writeFileSync, readFileSync, unlinkSync, existsSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { randomUUID } from "node:crypto";

interface DelegateParams {
    task: string;
    fork?: boolean;
    context?: string;
}

/**
 * Extracts the final assistant text from a Pi JSONL session file.
 */
function extractFinalAssistantMessage(jsonlPath: string): string {
    if (!existsSync(jsonlPath)) return "(Delegate session file not found.)";
    const lines = readFileSync(jsonlPath, "utf-8").split("\n").filter(Boolean);

    for (let i = lines.length - 1; i >= 0; i--) {
        try {
            const entry = JSON.parse(lines[i]);
            if (entry.type === "message" && entry.message?.role === "assistant") {
                const content = entry.message.content;
                if (typeof content === "string") return content;
                if (Array.isArray(content)) {
                    const textBlocks = content
                    .filter((b: any) => b.type === "text" && typeof b.text === "string")
                    .map((b: any) => b.text);
                    if (textBlocks.length > 0) return textBlocks.join("\n\n");
                }
            }
        } catch {
            // Skip malformed lines
        }
    }
    return "(Delegate completed without a text response.)";
}

/**
 * Formats a concise human-readable line from a Pi --mode json event.
 */
function formatEventLine(event: any): string | null {
    if (!event || typeof event !== "object") return null;

    switch (event.type) {
        case "turn_start":
            return "🧠 Thinking...";
        case "tool_execution_start": {
            const args = event.args ? JSON.stringify(event.args) : "";
            const preview = args.length > 72 ? args.slice(0, 69) + "..." : args;
            return `⚙ ${event.toolName}(${preview})`;
        }
        case "tool_execution_end":
            return event.isError
            ? `✖ ${event.toolName} failed`
            : `✔ ${event.toolName} done`;
        case "message_end": {
            if (event.message?.role === "assistant" && Array.isArray(event.message.content)) {
                const text = event.message.content
                .filter((b: any) => b.type === "text")
                .map((b: any) => b.text.trim())
                .join(" ");
                if (text) {
                    return `💬 ${text.length > 100 ? text.slice(0, 97) + "..." : text}`;
                }
            }
            return null;
        }
        case "agent_end":
            return "■ Delegate finished.";
        default:
            return null;
    }
}

/**
 * Sanitizes a session branch before handing it to a delegated child.
 *
 * Drops assistant tool calls that have no matching toolResult yet (dangling
 * calls). Replaying those would make pi-ai's transformMessages inject a
 * synthetic "No result provided" error result into the child. An assistant
 * turn that is nothing but dangling calls is omitted entirely; a partially
 * stripped turn has its stopReason flipped from "toolUse" to "stop".
 *
 * This logic is load-bearing (a deliberate bug fix) — preserve its behavior.
 */
function sanitizeBranchEntries(branch: any[]): any[] {
    // Collect toolCallIds that already have a toolResult somewhere in the branch.
    const resolvedToolCallIds = new Set<string>();
    for (const entry of branch) {
        const msg = (entry as any).message;
        if (msg && msg.role === "toolResult" && typeof msg.toolCallId === "string") {
            resolvedToolCallIds.add(msg.toolCallId);
        }
    }

    const sanitizedEntries: any[] = [];
    for (const entry of branch) {
        const msg = (entry as any).message;
        if (msg && msg.role === "assistant" && Array.isArray(msg.content)) {
            // Drop tool calls that have no matching tool result yet. The in-flight
            // delegate tool call (and any other still-pending calls) are dangling at
            // snapshot time; replaying them would make pi-ai's transformMessages
            // inject a synthetic "No result provided" error result into the child.
            const kept = msg.content.filter(
                (block: any) =>
                    !(block && block.type === "toolCall" && !resolvedToolCallIds.has(block.id))
            );
            if (kept.length === 0) {
                // The assistant turn was nothing but dangling tool calls — omit it.
                continue;
            }
            if (kept.length !== msg.content.length) {
                const sanitized = { ...msg, content: kept };
                if (sanitized.stopReason === "toolUse") {
                    sanitized.stopReason = "stop";
                }
                sanitizedEntries.push({ ...entry, message: sanitized });
                continue;
            }
        }
        sanitizedEntries.push(entry);
    }
    return sanitizedEntries;
}

/**
 * Writes a fresh Pi session JSONL file: a session header followed by the
 * (already sanitized) branch entries, one JSON object per line.
 */
function writeSessionFile(sessionPath: string, header: object, entries: any[]): void {
    const lines = [JSON.stringify(header)];
    for (const entry of entries) {
        lines.push(JSON.stringify(entry));
    }
    writeFileSync(sessionPath, lines.join("\n") + "\n", "utf-8");
}

/**
 * Prepended to the prompt of a context-inheriting child. Such a child still has
 * the `delegate` tool registered (to keep the prompt prefix KV-cache-stable) and
 * may see the parent's messages about delegating, so we tell it up front that the
 * tool is disabled here and it must finish the task directly instead of delegating
 * again.
 */
const SUBAGENT_CHILD_NOTICE =
    "Note: You are now running as a subagent - this session is a child of a parent conversation. " +
    "You are not allowed to call the `delegate` tool; any call to it will be rejected. " +
    "Do not delegate to further sub-agents - complete the task directly yourself.";

/**
 * Prepended to every child prompt. Tells the child it is a subagent whose final
 * response goes back to the parent, and that it should report back (rather than
 * push through) if it gets stuck or finds something unexpected.
 */
const SUBAGENT_BLURB =
    "You are a subagent: you were spawned to handle a single focused task. Your final response - and only your final response - is returned to the parent agent; intermediate messages and progress notes are not seen by the parent, so put everything the parent needs into that one final response. " +
    "If you run into any issues, get stuck, or come across something unexpected or concerning, do not push through or guess - stop and report back to the parent with your findings, concerns, and the current state of what you have done.";

/**
 * Builds the child prompt from the delegate task and optional extra context. A
 * subagent blurb is always prepended. When `inherit` is true the child inherits
 * the parent's context (and the delegate tool), so an additional notice is
 * prepended telling it not to delegate further.
 */
function buildPrompt(params: DelegateParams, inherit: boolean): string {
    const body = params.context
    ? `${params.task}\n\nAdditional context:\n${params.context}`
    : params.task;
    const withBlurb = `${SUBAGENT_BLURB}\n\n${body}`;
    return inherit ? `${SUBAGENT_CHILD_NOTICE}\n\n${withBlurb}` : withBlurb;
}

/**
 * Mutex-style lock serializing delegate runs: only one child may be active at
 * a time. Parallel children would contend for the same single-slot local model
 * server (and the parent's KV cache), so concurrent `delegate` calls queue up
 * instead of overlapping. FIFO ordering via a promise chain; `release` must be
 * called exactly once (always in a finally).
 */
let delegateLockTail: Promise<void> = Promise.resolve();

async function acquireDelegateLock(): Promise<() => void> {
    const previous = delegateLockTail;
    let release: () => void = () => {};
    delegateLockTail = new Promise<void>((resolve) => {
        release = resolve;
    });
    await previous;
    return release;
}

interface RunChildOptions {
    childArgs: string[];
    cwd: string;
    env: NodeJS.ProcessEnv;
    signal?: AbortSignal;
    onLog?: (line: string) => void;
    onStreamText?: (chunk: string) => void;
    onUpdate?: (update: any) => void;
}

/**
 * Spawns the delegated `pi` child process and streams its JSON events, invoking
 * onLog for each formatted event line, onStreamText for text deltas, and
 * onUpdate for every formatted line. Resolves with the child's exit code.
 */
function runChildProcess(opts: RunChildOptions): Promise<number> {
    const { childArgs, cwd, env, signal, onLog, onStreamText, onUpdate } = opts;
    return new Promise((resolve, reject) => {
        const child = spawn("pi", childArgs, {
            cwd,
            env,
            stdio: ["ignore", "pipe", "pipe"],
        });

        const onAbort = () => {
            child.kill("SIGTERM");
        };
        signal?.addEventListener("abort", onAbort, { once: true });

        let stdoutBuffer = "";
        child.stdout.on("data", (chunk: Buffer) => {
            stdoutBuffer += chunk.toString("utf-8");
            const lines = stdoutBuffer.split("\n");
            stdoutBuffer = lines.pop() ?? "";

            for (const line of lines) {
                if (!line.trim()) continue;
                try {
                    const evt = JSON.parse(line);
                    if (
                        evt.type === "message_update" &&
                        evt.assistantMessageEvent?.type === "text_delta"
                    ) {
                        onStreamText?.(evt.assistantMessageEvent.delta ?? "");
                    } else {
                        const formatted = formatEventLine(evt);
                        if (formatted) {
                            onLog?.(formatted);
                            onUpdate?.({ content: [{ type: "text", text: formatted }], details: {} });
                        }
                    }
                } catch {
                    // Non-JSON line
                }
            }
        });

        let stderrOutput = "";
        child.stderr.on("data", (chunk: Buffer) => {
            stderrOutput += chunk.toString("utf-8");
        });

        child.on("error", (err) => {
            signal?.removeEventListener("abort", onAbort);
            reject(err);
        });

        child.on("close", (code) => {
            signal?.removeEventListener("abort", onAbort);
            if (code !== 0 && stderrOutput.trim()) {
                onLog?.(`Stderr: ${stderrOutput.trim()}`);
            }
            resolve(code ?? 0);
        });
    });
}

/**
 * Builds the overlay's fixed single-line footer. The text reflects the current
 * scroll position so the user can see how far up they've scrolled and how to
 * re-pin to the live bottom.
 */
function buildDelegateFooter(theme: any, width: number, offset: number): Box {
    const footerText = offset > 0
    ? `↑↓/PgUp/PgDn scroll (${offset} above) • End/G follow • Esc abort`
    : `Auto-following • ↑↓/PgUp/PgDn scroll • End/G follow • Esc abort`;
    const footerBox = new Box(1, 0, (s) => theme.bg("toolPendingBg", s));
    footerBox.addChild(new Text(theme.fg("dim", footerText), 0, 0));
    return footerBox;
}

/**
 * Renders the delegate overlay's scrollable body and returns the exact lines to
 * display plus the maximum scroll offset. The full log and live text are kept
 * (no truncation); pi-tui clips overlays top-down at `maxHeight`, so we mirror
 * that resolution here and bottom-anchor a viewport that always leaves room for
 * the fixed title bar and footer — newest output is visible by default and the
 * user can scroll up through the entire history. The title is rendered as its
 * own box outside the scroll region so it never scrolls off screen.
 */
function renderDelegateOverlay(opts: {
    logs: string[];
    liveText: string;
    inheritContext: boolean;
    task: string;
    theme: any;
    width: number;
    scrollOffset: number;
}): { lines: string[]; maxScroll: number } {
    const { logs, liveText, inheritContext, task, theme, width, scrollOffset } = opts;

    // Fixed title bar: rendered as its own box and prepended to the output so it
    // never scrolls off screen (only the body below scrolls). The task text is
    // appended inline; whitespace is collapsed, and the whole title is truncated
    // to a single line (with an ellipsis) so it never wraps.
    const modeLabel = inheritContext ? "Fork Running" : "Subagent Running";
    const taskInline = task.replace(/\s+/g, " ").trim();
    const titleContent = taskInline
        ? `${theme.fg("accent", theme.bold(`➤ ${modeLabel}`))} ${theme.fg("text", `• ${taskInline}`)}`
        : theme.fg("accent", theme.bold(`➤ ${modeLabel}`));
    const titleBox = new Box(1, 1, (s) => theme.bg("toolPendingBg", s));
    // Truncate to one line: the box has paddingX=1 on each side (the Text has
    // paddingX=0), so the content width is width - 2. truncateToWidth is
    // ANSI-aware and appends a reset, so the accent styling survives the cut.
    titleBox.addChild(new Text(truncateToWidth(titleContent, Math.max(1, width - 2), "…"), 0, 0));
    const titleLines = titleBox.render(width);

    // Scrollable body: log lines and live text only (the title lives outside this).
    const innerBox = new Box(1, 1, (s) => theme.bg("toolPendingBg", s));
    for (const l of logs) {
        innerBox.addChild(new Text(theme.fg("muted", l), 0, 0));
    }

    if (liveText.trim()) {
        innerBox.addChild(new Spacer(1));
        innerBox.addChild(new Text(theme.fg("text", liveText.trim()), 0, 0));
    }

    const allLines = innerBox.render(width);

    // Mirror pi-tui's overlay maxHeight resolution (floor(termHeight * 0.8)) so the
    // lines we return never exceed it; otherwise pi-tui's top-down clip would cut the
    // footer. Reserve the footer's actual height for the viewport (measured with the
    // longest footer variant so the total stays within maxHeight even if it wraps).
    const termHeight = process.stdout.rows || Number(process.env.LINES) || 24;
    const maxHeight = Math.max(1, Math.min(Math.floor(termHeight * 0.8), termHeight));
    const footerHeight = buildDelegateFooter(theme, width, 0).render(width).length;
    const titleHeight = titleLines.length;
    const viewportHeight = Math.max(1, maxHeight - footerHeight - titleHeight);

    const maxScroll = Math.max(0, allLines.length - viewportHeight);
    const offset = Math.min(scrollOffset, maxScroll);

    const endIdx = Math.max(viewportHeight, allLines.length - offset);
    const startIdx = Math.max(0, endIdx - viewportHeight);
    const visibleLines = allLines.slice(startIdx, endIdx);

    const footerLines = buildDelegateFooter(theme, width, offset).render(width);

    return { lines: [...titleLines, ...visibleLines, ...footerLines], maxScroll };
}

/**
 * Polls until the overlay component factory reports it started, the frontend's
 * custom() promise settles, or the grace window expires. Frontends that cannot
 * host custom components/overlays never invoke the factory (pi's RPC mode,
 * for instance, resolves custom() with undefined and ignores it), so this
 * keeps the delegate from waiting forever — the caller then falls back to a
 * headless run.
 */
async function waitForOverlayStart(
    isStarted: () => boolean,
    isSettled: () => boolean,
    graceMs = 250
): Promise<boolean> {
    const deadline = Date.now() + graceMs;
    while (Date.now() < deadline) {
        if (isStarted()) return true;
        if (isSettled()) return false;
        await new Promise((resolve) => setTimeout(resolve, 25));
    }
    return isStarted();
}

interface DelegateOverlayDeps {
    tui: any;
    theme: any;
    done: (...args: any[]) => void;
    task: string;
    inheritContext: boolean;
    childArgs: string[];
    cwd: string;
    childEnv: NodeJS.ProcessEnv;
    signal?: AbortSignal;
    onUpdate?: (update: any) => void;
}

/**
 * Creates the delegate overlay component. Seeds the log/live-text state, kicks off
 * the child process immediately, and wires Esc/Ctrl+C plus child completion to
 * the overlay's `done` callback.
 */
function createDelegateOverlay(deps: DelegateOverlayDeps) {
    const { tui, theme, done, task, inheritContext, childArgs, cwd, childEnv, signal, onUpdate } = deps;
    // Some frontends hand out a partial tui object; a rendering hiccup must
    // never take down child-process event handling. Progress still flows to
    // the caller through onUpdate.
    const requestRender = () => {
        try {
            tui?.requestRender?.();
        } catch {
            // Rendering unavailable in this frontend; ignore.
        }
    };
    const logs: string[] = [`Task: ${task}`];
    let liveText = "";
    let finished = false;
    let scrollOffset = 0; // 0 = pinned to bottom; > 0 = scrolled up N lines
    let lastMaxScroll = 0;

    const renderOverlay = (width: number) => {
        const result = renderDelegateOverlay({ logs, liveText, inheritContext, task, theme, width, scrollOffset });
        lastMaxScroll = result.maxScroll;
        return result.lines;
    };

    runChildProcess({
        childArgs,
        cwd,
        env: childEnv,
        signal,
        onLog: (line) => {
            logs.push(line);
            liveText = "";
            requestRender();
        },
        onStreamText: (delta) => {
            liveText += delta;
            requestRender();
        },
        onUpdate,
    })
    .catch((err) => {
        logs.push(`Error: ${err instanceof Error ? err.message : String(err)}`);
    })
    .finally(() => {
        if (!finished) {
            finished = true;
            done();
        }
    });

    return {
        render: (width: number) => renderOverlay(width),
        invalidate: () => {},
        handleInput: (data: string) => {
            // Allow Escape or Ctrl+C to cancel early
            if (data === "\x1b" || data === "\x03") {
                if (!finished) {
                    finished = true;
                    done();
                }
                return;
            }
            // Scroll up (Up / k), scroll down toward the bottom (Down / j)
            if (data === "\x1b[A" || data === "k") {
                scrollOffset = Math.min(lastMaxScroll, scrollOffset + 3);
                requestRender();
            } else if (data === "\x1b[B" || data === "j") {
                scrollOffset = Math.max(0, scrollOffset - 3);
                requestRender();
            }
            // PageUp / PageDown
            else if (data === "\x1b[5~") {
                scrollOffset = Math.min(lastMaxScroll, scrollOffset + 12);
                requestRender();
            } else if (data === "\x1b[6~") {
                scrollOffset = Math.max(0, scrollOffset - 12);
                requestRender();
            }
            // End / G: jump back to the live bottom tail
            else if (data === "\x1b[F" || data === "\x1b[4~" || data === "G") {
                scrollOffset = 0;
                requestRender();
            }
        },
    };
}

export default function delegateExtension(pi: ExtensionAPI) {
    const delegateDepth = Number(process.env.PI_DELEGATE_DEPTH ?? "0");
    // Set by the parent delegate when spawning the child: "true" = the child inherited
    // the conversation branch; anything else = fresh, empty context.
    const delegateContext = process.env.PI_DELEGATE_CONTEXT === "true";

    // Recursion guard, KV-cache friendly:
    // - Fresh-context children (PI_DELEGATE_CONTEXT !== "true") skip registration entirely —
    //   no inherited history, so there is no cached prefix to preserve anyway.
    // - Context-inheriting children keep the tool registered so their tool list — and thus
    //   the prompt prefix — matches the parent's, letting the server reuse its KV cache.
    //   The tool body below refuses to execute inside a child to prevent recursion.
    if (delegateDepth > 0 && !delegateContext) {
        return;
    }

    pi.registerTool({
        name: "delegate",
        label: "Delegate Task",
        description:
        "Delegate a focused task to a child agent (subagent) that runs hands-free, then return its final response. Prefer delegating self-contained work to keep the main context lean.",
        parameters: Type.Object({
            task: Type.String({
                description: "Clear instructions for what the delegated agent should accomplish and report back.",
            }),
            fork: Type.Optional(
                Type.Boolean({
                    default: false,
                    description:
                        "True to fork the current conversation branch to the child; false (default) to start with a fresh, empty context.",
                })
            ),
            context: Type.Optional(
                Type.String({
                    description: "Optional extra constraints, file paths, or focus notes for the delegate.",
                })
            ),
        }),

        async execute(_toolCallId, params: DelegateParams, signal, onUpdate, ctx: ExtensionContext) {
            // Recursion guard: this tool stays registered in context-inheriting children
            // (to keep the prompt prefix KV-cacheable) but must never run inside one.
            if (Number(process.env.PI_DELEGATE_DEPTH ?? "0") > 0) {
                return {
                    content: [{
                        type: "text",
                        text: "Error: the delegate tool is disabled inside a delegated child session. Do not attempt to delegate recursively.",
                    }],
                    details: { error: "delegate_disabled_in_child" },
                    isError: true,
                };
            }

            // 1. Snapshot the active branch into a temporary JSONL session file
            const inheritContext = params.fork ?? false;
            const delegateId = randomUUID();
            const tmpSessionPath = join(tmpdir(), `pi-delegate-${delegateId}.jsonl`);

            const header = {
                type: "session",
                version: 3,
                id: delegateId,
                timestamp: new Date().toISOString(),
                cwd: process.cwd(),
            };

            const branchEntries = inheritContext
            ? sanitizeBranchEntries(ctx.sessionManager.getBranch())
            : [];
            writeSessionFile(tmpSessionPath, header, branchEntries);

            const prompt = buildPrompt(params, inheritContext);

            // Child args: fresh process against a new session file (branch inherited or not)
            const childArgs = [
                "--session",
                tmpSessionPath,
                "--mode",
                "json",
                "-p",
                prompt,
            ];

            const childCwd = process.cwd();
            const childEnv = {
                ...process.env,
                PI_DELEGATE_DEPTH: String(Number(process.env.PI_DELEGATE_DEPTH ?? "0") + 1),
                PI_DELEGATE_CONTEXT: String(inheritContext),
            };

            const cleanup = () => {
                try {
                    if (existsSync(tmpSessionPath)) unlinkSync(tmpSessionPath);
                } catch {
                    // Ignore cleanup errors
                }
            };

            // 2. Run child process and render live progress in a TUI overlay.
            // Frontends that cannot host the overlay (RPC-based UIs, minimal
            // hosts) never invoke the component factory, or reject outright —
            // detect that and fall back to a headless run so the delegate
            // still works without the overlay.
            //
            // Serialize: only one delegate child at a time. The lock is taken
            // after the prompt is initialized and before any child is spawned
            // or any overlay created, and held for the whole run.
            const releaseLock = await acquireDelegateLock();
            try {
                let ranWithOverlay = false;
                let headlessRun = false;

                if (ctx.hasUI) {
                    let overlayStarted = false;
                    let overlaySettled = false;

                    const overlayPromise = ctx.ui
                        .custom<void>(
                            (tui, theme, _kb, done) => {
                                if (headlessRun) {
                                    // The headless fallback already launched the
                                    // child; don't start a second one.
                                    done();
                                    return {
                                        render: () => [],
                                        invalidate: () => {},
                                        handleInput: () => {},
                                    };
                                }
                                overlayStarted = true;
                                return createDelegateOverlay({
                                    tui,
                                    theme,
                                    done,
                                    task: params.task,
                                    inheritContext,
                                    childArgs,
                                    cwd: childCwd,
                                    childEnv,
                                    signal,
                                    onUpdate,
                                });
                            },
                            {
                                overlay: true,
                                overlayOptions: {
                                    anchor: "center",
                                    width: "85%",
                                    maxHeight: "80%",
                                },
                            }
                        )
                        .then(() => {
                            overlaySettled = true;
                        })
                        .catch(() => {
                            // Overlay creation failed; the fallback below runs
                            // the child headlessly instead.
                            overlaySettled = true;
                        });

                    const started = await waitForOverlayStart(
                        () => overlayStarted,
                        () => overlaySettled
                    );
                    if (started) {
                        ranWithOverlay = true;
                        await overlayPromise;
                    }
                }

                if (!ranWithOverlay) {
                    headlessRun = true;
                    await runChildProcess({
                        childArgs,
                        cwd: childCwd,
                        env: childEnv,
                        signal,
                        onUpdate,
                    });
                }

                // 3. Read final assistant response from the delegate's JSONL session and return it
                const finalResponse = extractFinalAssistantMessage(tmpSessionPath);

                return {
                    content: [{ type: "text", text: finalResponse }],
                    details: { delegateId },
                };
            } finally {
                releaseLock();
                cleanup();
            }
        },
    });
}
