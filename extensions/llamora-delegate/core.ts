import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { DelegateParams, DelegateRunResult } from "./types.ts";
import { buildPrompt } from "./definition.ts";
import { createDelegateSession, extractFinalAssistantMessage } from "./session.ts";
import { parentLacksWriteAndEdit, buildChildSpawnPlan, buildChildEnv } from "./spawn.ts";
import { runDelegateChild } from "./runner.ts";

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

/**
 * The shared delegate run, used by both the `delegate` tool's execute() and
 * the /delegate* slash commands. Everything mode-dependent (read-only
 * defaulting, write/edit exclusion, session snapshot, spawn plan, overlay vs
 * headless) is resolved here so the two entry points cannot drift apart.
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

    const inheritContext = params.fork ?? false;
    // Default read-only to the parent's own state: a parent launched with
    // write/edit excluded (the read-only desktop launcher) is already
    // sandboxed, and its children should stay that way.
    const parentReadOnly = parentLacksWriteAndEdit();
    const readOnly = params.read_only ?? parentReadOnly;
    // Drop write/edit for fresh read-only children, and for forks of a
    // read-only parent (matching the parent's tool list for KV-cache
    // stability). Forks of a writable parent keep them registered.
    const excludeTools = readOnly && (!inheritContext || parentReadOnly);

    // 1. Snapshot the child's session file (branch inherited when forking).
    const session = createDelegateSession(inheritContext, ctx);
    try {
        // 2. Build the child prompt and spawn plan (bwrap-wrapped when
        //    read_only and the parent isn't already sandboxed).
        const prompt = buildPrompt(params, inheritContext, readOnly, excludeTools);
        const { childCommand, childArgs } = buildChildSpawnPlan({
            readOnly,
            parentReadOnly,
            excludeTools,
            sessionPath: session.sessionPath,
            prompt,
        });

        // 3. Run the child (overlay or headless), serialized by the delegate lock.
        await runDelegateChild({
            task: params.task,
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