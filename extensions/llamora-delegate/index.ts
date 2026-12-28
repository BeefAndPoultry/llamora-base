import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { DelegateParams } from "./types.ts";
import { DELEGATE_DESCRIPTION, DELEGATE_DESCRIPTION_READONLY, buildDelegateParameters } from "./definition.ts";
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

    // A read-only parent (no write/edit at startup) drops read_only from the
    // parameter schema — the child is always read-only — so it also gets a
    // description variant that doesn't reference the parameter.
    const parentReadOnly = parentLacksWriteAndEdit();

    pi.registerTool({
        name: "delegate",
        label: "Delegate Task",
        description: parentReadOnly ? DELEGATE_DESCRIPTION_READONLY : DELEGATE_DESCRIPTION,
        parameters: buildDelegateParameters(!parentReadOnly),

        async execute(_toolCallId, params: DelegateParams, signal, onUpdate, ctx: ExtensionContext) {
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
    // skip everything.
    registerDelegateCommands(pi);
}