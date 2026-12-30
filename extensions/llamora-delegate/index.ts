import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { DelegateParams } from "./types.ts";
import { MAX_BATCH_TASKS } from "./types.ts";
import { buildDelegateDescription, buildDelegateParameters } from "./definition.ts";
import { loadDelegateConfig } from "./config.ts";
import { parentLacksWriteAndEdit } from "./spawn.ts";
import { runDelegateTask, DelegateRecursionError } from "./core.ts";
import { registerDelegateCommands } from "./commands.ts";

function delegateDisabledInChildError() {
    return {
        content: [{
            type: "text",
            text: "Error: the delegate tool is disabled inside a delegated child session. Do not attempt to delegate recursively.",
        }],
        details: { error: "delegate_disabled_in_child" },
        isError: true,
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

    // Per-installation config (~/.pi/agent/llamora-delegate.json): shapes the
    // tool definition the model sees (one toggle per feature; disabled
    // features are omitted from the schema and never mentioned). The
    // definition surface is read once here — apply changes with /reload or a
    // new session; the runtime policy (read_only_default) is re-read per run
    // in core.ts, so it takes effect immediately.
    const config = loadDelegateConfig();

    // A read-only parent (no write/edit at startup) drops read_only from the
    // parameter schema — the child is always read-only — and the description
    // stays silent about it (no read-only clause).
    const parentReadOnly = parentLacksWriteAndEdit();

    pi.registerTool({
        name: "delegate",
        label: "Delegate Task",
        description: buildDelegateDescription(config),
        parameters: buildDelegateParameters(!parentReadOnly, config),

        async execute(_toolCallId, params: DelegateParams, signal, onUpdate, ctx: ExtensionContext) {
            // Defensive rewrites: disabled features are omitted from the
            // schema, but a model may still send those parameters (stale
            // habit or prompt injection) — the config wins either way:
            // - fork disabled: never fork a child.
            // - read_only disabled: read_only_default decides for every child
            //   (a read-only parent still forces the sandbox — see core.ts).
            // - batching disabled: unwrap a single-element array; reject
            //   bigger batches (there is no batch surface for the model).
            // - chain disabled (or batching off): never chain.
            // - context disabled: drop the shared instructions.
            if (!config.fork) {
                params = { ...params, fork: false };
            }
            if (!config.read_only) {
                params = { ...params, read_only: config.read_only_default };
            }
            // An empty task array is invalid however batching is configured:
            // there is no single task to unwrap to, and TypeBox's minItems is
            // not enforced by pi's validation (same reason as the cap below).
            if (Array.isArray(params.task) && params.task.length === 0) {
                return {
                    content: [{
                        type: "text",
                        text: "Error: the task array is empty; pass at least one task.",
                    }],
                    details: { error: "empty_batch" },
                    isError: true,
                };
            }
            if (!config.batching && Array.isArray(params.task)) {
                if (params.task.length === 1) {
                    params = { ...params, task: params.task[0] };
                } else {
                    return {
                        content: [{
                            type: "text",
                            text: "Error: batching is disabled in this installation's configuration; pass a single task string instead of an array.",
                        }],
                        details: { error: "batching_disabled" },
                        isError: true,
                    };
                }
            }
            if (!config.chain || !config.batching) {
                params = { ...params, chain: false };
            }
            if (!config.context) {
                params = { ...params, context: undefined };
            }
            // Sanity cap on batch size. pi's validation does not run TypeBox
            // refinements, so an oversized array is caught here instead.
            if (Array.isArray(params.task) && params.task.length > MAX_BATCH_TASKS) {
                return {
                    content: [{
                        type: "text",
                        text: `Error: a single delegate call accepts at most ${MAX_BATCH_TASKS} tasks; got ${params.task.length}. Split the batch across multiple calls.`,
                    }],
                    details: { error: "batch_too_large" },
                    isError: true,
                };
            }
            try {
                return await runDelegateTask(params, ctx, signal, onUpdate);
            } catch (err) {
                if (err instanceof DelegateRecursionError) {
                    return delegateDisabledInChildError();
                }
                throw err;
            }
        },
    });

    // Manual trigger surface: /delegate, /delegate-fork, /delegate-ro.
    // Registered under the same recursion guard as the tool, so context-
    // inheriting children keep them registered (harmless) and fresh children
    // skip everything. Commands ignore the tool-definition shaping (every
    // mode stays available even when the corresponding feature is disabled
    // for the tool); the one exception is read_only_default, a system-wide
    // sandboxing policy applied in core.ts.
    registerDelegateCommands(pi);
}
