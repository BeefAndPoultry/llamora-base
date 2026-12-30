import type { RunDelegateOptions } from "./types.ts";
import { runChildProcess } from "./child.ts";
import { createDelegateOverlay, waitForOverlayStart } from "./overlay.ts";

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

/**
 * Runs the delegate child to completion, serialized behind the delegate lock
 * (only one child at a time). Renders live progress in a TUI overlay when the
 * frontend supports it; frontends that cannot host the overlay (RPC-based UIs,
 * minimal hosts) never invoke the component factory or reject outright, so we
 * detect that and fall back to a headless run.
 */
export async function runDelegateChild(opts: RunDelegateOptions): Promise<void> {
    const { task, inheritContext, childCommand, childArgs, childEnv, signal, onUpdate, ctx } = opts;
    const childCwd = process.cwd();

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
                            task,
                            inheritContext,
                            childCommand,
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
                childCommand,
                childArgs,
                cwd: childCwd,
                env: childEnv,
                signal,
                onUpdate,
            });
        }
    } finally {
        releaseLock();
    }
}