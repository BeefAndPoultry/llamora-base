import type { ExtensionAPI, ExtensionCommandContext } from "@earendil-works/pi-coding-agent";
import { Text } from "@earendil-works/pi-tui";
import type { DelegateParams } from "./types.ts";
import { runDelegateTask } from "./core.ts";

/**
 * Slash-command surface for manually triggering the delegate tool.
 *
 * The tool keeps the full parameter matrix for the model; these commands give
 * a human three fixed presets instead of flag parsing (the args string pi
 * hands a handler is raw and untrimmed, so flags would mean writing a real
 * parser for questionable value):
 *
 *   /delegate <task>        fresh-context child, read-only defaulting to the parent
 *   /delegate-fork <task>   child inherits the current conversation branch
 *   /delegate-ro <task>     child runs in the read-only bubblewrap sandbox
 *
 * All three share runDelegateTask, so they cannot drift from the tool.
 *
 * Commands ignore the per-installation config entirely: llamora-delegate.json
 * shapes only the tool definition the model sees, while the slash commands
 * are the human surface and keep every mode available — /delegate-fork works
 * even when the fork feature is disabled for the tool.
 */

interface CommandSpec {
    name: string;
    description: string;
    fork: boolean;
    /** undefined = defer to the read_only_default policy (a read-only parent always forces the sandbox); true = force the sandbox. */
    readOnly: boolean | undefined;
}

const COMMANDS: CommandSpec[] = [
    {
        name: "delegate",
        description: "Delegate a task to a child agent with a fresh context. Usage: /delegate <task>",
        fork: false,
        readOnly: undefined,
    },
    {
        name: "delegate-fork",
        description: "Delegate a task to a child agent that inherits this conversation's context. Usage: /delegate-fork <task>",
        fork: true,
        readOnly: undefined,
    },
    {
        name: "delegate-ro",
        description: "Delegate a task to a child agent in a read-only bubblewrap sandbox (no file changes). Usage: /delegate-ro <task>",
        fork: false,
        readOnly: true,
    },
];

function makeHandler(spec: CommandSpec, pi: ExtensionAPI) {
    return async (args: string, ctx: ExtensionCommandContext) => {
        let task = args.trim();
        if (!task) {
            // No task given: ask for one when the UI can host a dialog
            // (interactive mode only; headless runs get the usage hint).
            const entered = await ctx.ui.input(`Delegate task (${spec.name}):`);
            task = (entered ?? "").trim();
        }
        if (!task) {
            ctx.ui.notify(`Usage: /${spec.name} <task>`, "warning");
            return;
        }

        // Command handlers get no abort signal (there may be no agent turn to
        // abort), so each run gets its own controller.
        const controller = new AbortController();
        try {
            const params: DelegateParams = {
                task,
                fork: spec.fork,
                read_only: spec.readOnly,
            };
            const result = await runDelegateTask(params, ctx, controller.signal);

            // Surface the result in the parent session: a custom message that
            // participates in the LLM context (rendered by the renderer
            // registered in registerDelegateCommands). triggerTurn: false
            // keeps the parent idle — the user continues the conversation
            // themselves, and the model sees the result on its next turn.
            // Thrown errors (recursion, spawn failures) skip this and surface
            // as the error toast in the catch below.
            const text = result.content.map((c) => c.text).join("\n\n").trim() || "(no response)";
            await pi.sendMessage(
                {
                    customType: "delegate-result",
                    content: text,
                    display: true,
                    details: { command: spec.name, fork: spec.fork, readOnly: spec.readOnly },
                },
                { triggerTurn: false }
            );

            // Commands always run a single task, so delegateId is always set;
            // the optional chain just keeps the type honest.
            ctx.ui.notify(`Delegate finished (${result.details.delegateId?.slice(0, 8) ?? "batch"})`, "info");
        } catch (err) {
            ctx.ui.notify(`Delegate failed: ${err instanceof Error ? err.message : String(err)}`, "error");
        }
    };
}

export function registerDelegateCommands(pi: ExtensionAPI): void {
    // Render manually-triggered delegate results in the transcript: a header
    // line with the command name and mode badges, then the child's final
    // response. The message itself is injected via pi.sendMessage (see
    // makeHandler), which also puts it into the parent's LLM context.
    pi.registerMessageRenderer("delegate-result", (message, options, theme) => {
        const details = (message.details ?? {}) as Record<string, unknown>;
        const command = typeof details.command === "string" ? details.command : "delegate";
        const badges = [
            details.fork === true ? "fork" : "fresh",
            details.readOnly === true ? "read-only" : "writable",
        ].join(" · ");
        const header = theme.fg("accent", `[/${command} · ${badges}]`);
        const body =
            typeof message.content === "string" && message.content.trim() ? message.content : "(no response)";
        return new Text(`${header}\n${body}`, options.outputPad, 0);
    });

    for (const spec of COMMANDS) {
        pi.registerCommand(spec.name, {
            description: spec.description,
            handler: makeHandler(spec, pi),
        });
    }
}