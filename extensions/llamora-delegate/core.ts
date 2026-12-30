import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { DelegateConfig, DelegateParams, DelegateRunResult } from "./types.ts";
import { buildPrompt } from "./definition.ts";
import { createDelegateSession, extractFinalAssistantMessage } from "./session.ts";
import { parentLacksWriteAndEdit, buildChildSpawnPlan, buildChildEnv } from "./spawn.ts";
import { runDelegateChild } from "./runner.ts";
import { loadDelegateConfig } from "./config.ts";

/**
 * Thrown when delegate is invoked inside a delegated child session (recursion).
 * The tool converts this into its isError result shape; the slash commands
 * surface it as an error notification.
 */
export class DelegateRecursionError extends Error {
    constructor() {
        super("delegate is disabled inside a delegated child session. Do not attempt to delegate recursively.");
        this.name = "DelegateRecursionError";
    }
}

/** Flattens whitespace and truncates a task to one line for result headers. */
function taskPreview(task: string, maxLen = 100): string {
    const flat = task.replace(/\s+/g, " ").trim();
    return flat.length > maxLen ? `${flat.slice(0, maxLen - 2)}…` : flat;
}

/**
 * Runs a single delegate task end to end: session snapshot, prompt, spawn
 * plan, locked child run, final-response extraction, cleanup.
 *
 * `label` is an optional display prefix (e.g. "[2/5]") shown in the overlay
 * title for batch runs; the single-task path passes none, so its result keeps
 * the pre-batch shape (delegateId detail, no per-task header). Note the
 * read-only resolution is *not* identical to the pre-batch one: a child is
 * sandboxed when the parent is read-only OR when `read_only_default` is set
 * (see the resolution below).
 */
async function runSingleDelegateTask(
    task: string,
    params: DelegateParams,
    ctx: ExtensionContext,
    signal: AbortSignal | undefined,
    onUpdate: ((update: any) => void) | undefined,
    label?: string,
    chainedResults?: string,
    config: DelegateConfig,
): Promise<DelegateRunResult> {
    const inheritContext = params.fork ?? false;
    // A read-only parent (launched with write/edit excluded — the read-only
    // desktop launcher) ALWAYS sandboxes its children, regardless of params
    // or config: the description promises "you cannot request a writable
    // child", so an explicit read_only: false must not escape the sandbox.
    // Otherwise read_only_default decides for every child system-wide (the
    // tool path already forced it defensively in index.ts; the ?? still
    // covers direct callers like the slash commands). `config` is required so
    // a caller can never silently drop the policy.
    const parentReadOnly = parentLacksWriteAndEdit();
    const readOnly = parentReadOnly || (params.read_only ?? config.read_only_default === true);
    // Drop write/edit for fresh read-only children, and for forks of a
    // read-only parent (matching the parent's tool list for KV-cache
    // stability). Forks of a writable parent keep them registered.
    const excludeTools = readOnly && (!inheritContext || parentReadOnly);

    // 1. Snapshot the child's session file (branch inherited when forking).
    const session = createDelegateSession(inheritContext, ctx);
    try {
        // 2. Build the child prompt and spawn plan (bwrap-wrapped when
        //    read_only and the parent isn't already sandboxed). In chain mode
        //    the accumulated earlier-task responses ride along with the prompt.
        const prompt = buildPrompt(task, params.context, inheritContext, readOnly, excludeTools, chainedResults);
        const { childCommand, childArgs } = buildChildSpawnPlan({
            readOnly,
            parentReadOnly,
            excludeTools,
            sessionPath: session.sessionPath,
            prompt,
        });

        // 3. Run the child (overlay or headless), serialized by the delegate lock.
        await runDelegateChild({
            task: label ? `${label} ${task}` : task,
            inheritContext,
            childCommand,
            childArgs,
            childEnv: buildChildEnv(inheritContext),
            signal,
            onUpdate,
            ctx,
        });

        // 4. Read the child's final assistant response out of its session file.
        return {
            content: [{ type: "text", text: extractFinalAssistantMessage(session.sessionPath) }],
            details: { delegateId: session.delegateId },
        };
    } finally {
        session.cleanup();
    }
}

/**
 * The shared delegate run, used by both the `delegate` tool's execute() and
 * the /delegate* slash commands. Everything mode-dependent (read-only
 * defaulting, write/edit exclusion, session snapshot, spawn plan, overlay vs
 * headless) is resolved here so the two entry points cannot drift apart.
 *
 * `task` may be a single string or an array of independent tasks. Arrays run
 * sequentially (the delegate lock serializes children anyway — the local model
 * server is single-slot), sharing one `context`/`fork`/`read_only` setting,
 * and continue on error: a failed task is reported inline and the rest still
 * run. A single-task array collapses to exactly the pre-batch result shape.
 *
 * With `chain: true` the batch becomes a relay: each task after the first
 * receives the final response of the immediately preceding task appended to
 * its prompt via `chainedResults`, so later tasks can build on earlier
 * results. If the preceding task failed there is no response to pass (the
 * next task runs without chain input), and the batch continues. The chained
 * text is display-only — overlays and result headers keep showing the
 * original task text. Chain mode is ignored for single-task calls (there is
 * nothing to chain).
 *
 * `onUpdate` is the tool's streaming-update callback; slash commands pass
 * none, since the overlay shows live progress on its own.
 */
export async function runDelegateTask(
    params: DelegateParams,
    ctx: ExtensionContext,
    signal: AbortSignal | undefined,
    onUpdate?: (update: any) => void,
): Promise<DelegateRunResult> {
    if (Number(process.env.PI_DELEGATE_DEPTH ?? "0") > 0) {
        throw new DelegateRecursionError();
    }

    // Config is read once per run (cheap; reflects edits made since /reload).
    const config = loadDelegateConfig();
    const tasks = Array.isArray(params.task) ? params.task : [params.task];
    const chainEnabled = params.chain ?? false;

    // Single task: today's shape, unchanged (no header, delegateId detail).
    // Chain mode has no meaning here — there are no earlier tasks to chain.
    if (tasks.length === 1) {
        return runSingleDelegateTask(tasks[0], params, ctx, signal, onUpdate, undefined, undefined, config);
    }

    // Batch: one text block per task, headed with its position and a one-line
    // preview; details carry every child's delegate id.
    const blocks: Array<{ type: "text"; text: string }> = [];
    const delegateIds: string[] = [];
    // Chain mode: the immediately preceding task's final response, passed
    // straight into the next task's prompt (a relay, not an accumulated log).
    // Reset to undefined when a task fails — a failed task has no response to
    // hand on.
    let previousResponse: string | undefined;
    let anyFailed = false;

    for (let i = 0; i < tasks.length; i++) {
        const label = `[Task ${i + 1}/${tasks.length}]`;
        // An aborted batch stops before the next child spawns; the tasks that
        // already ran keep their results. Summarize how many were skipped so a
        // truncated batch is not silently short.
        if (signal?.aborted) {
            const skipped = tasks.length - i;
            blocks.push({
                type: "text",
                text: `${label} Batch cancelled before this task started (abort requested); ${skipped} task${skipped === 1 ? "" : "s"} skipped.`,
            });
            break;
        }
        try {
            const result = await runSingleDelegateTask(
                tasks[i],
                params,
                ctx,
                signal,
                onUpdate,
                label,
                chainEnabled ? previousResponse : undefined,
                config,
            );
            if (result.details.delegateId) delegateIds.push(result.details.delegateId);
            const resultText = result.content.map((c) => c.text).join("\n\n");
            blocks.push({
                type: "text",
                text: `${label} ${taskPreview(tasks[i])}\n\n${resultText}`,
            });
            if (chainEnabled) previousResponse = resultText;
        } catch (err) {
            anyFailed = true;
            const message = err instanceof Error ? err.message : String(err);
            blocks.push({
                type: "text",
                text: `${label} ${taskPreview(tasks[i])}\n\nDELEGATE FAILED: ${message}`,
            });
            if (chainEnabled) previousResponse = undefined;
        }
    }

    return {
        content: blocks,
        details: { delegateIds },
        ...(anyFailed ? { isError: true } : {}),
    };
}
