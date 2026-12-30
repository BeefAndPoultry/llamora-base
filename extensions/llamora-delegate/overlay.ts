import { Text, Box, Spacer, truncateToWidth } from "@earendil-works/pi-tui";
import type { TuiMouseEvent } from "@earendil-works/pi-tui";
import type { DelegateOverlayDeps } from "./types.ts";
import { runChildProcess } from "./child.ts";

/**
 * Builds the overlay's fixed single-line footer. The text reflects the current
 * scroll position so the user can see how far up they've scrolled and how to
 * re-pin to the live bottom.
 */
export function buildDelegateFooter(theme: any, width: number, offset: number): Box {
    const footerText = offset > 0
    ? `↑↓/PgUp/PgDn/wheel scroll (${offset} above) • End/G follow • Esc abort`
    : `Auto-following • ↑↓/PgUp/PgDn/wheel scroll • End/G follow • Esc abort`;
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
export function renderDelegateOverlay(opts: {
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
export async function waitForOverlayStart(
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

/**
 * Creates the delegate overlay component. Seeds the log/live-text state, kicks off
 * the child process immediately, and wires Esc/Ctrl+C plus child completion to
 * the overlay's `done` callback.
 */
export function createDelegateOverlay(deps: DelegateOverlayDeps) {
    const { tui, theme, done, task, inheritContext, childCommand, childArgs, cwd, childEnv, signal, onUpdate } = deps;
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
        childCommand,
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
        // Mouse input arrives here (not via handleInput) when pi runs in
        // fullscreen mode: wheel events are dispatched to the topmost overlay
        // under the pointer first, and only fall through to the transcript's
        // ScrollView when unhandled. Consume them so scrolling the overlay
        // never scrolls the transcript behind it. Negative wheelDelta scrolls
        // up (toward older output), matching the ↑/k keys.
        handleMouse: (event: TuiMouseEvent) => {
            if (event.type === "wheel" && event.wheelDelta) {
                const previous = scrollOffset;
                scrollOffset = Math.max(0, Math.min(lastMaxScroll, scrollOffset - event.wheelDelta));
                return { handled: true, render: scrollOffset !== previous };
            }
            return undefined;
        },
    };
}