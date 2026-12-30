import { Type } from "@sinclair/typebox";
import type { DelegateConfig } from "./types.ts";
import { MAX_BATCH_TASKS } from "./types.ts";

/**
 * The delegate tool's definition surface: the tool description, the parameter
 * schema, and the child-prompt construction live together because they are
 * all "how the tool presents itself" — tuned in lockstep (e.g. the read_only
 * parameter, whose description carries the read-only push, and the sandbox
 * note).
 */

/**
 * The tool description is assembled from fragments so that every config
 * toggle can drop its own piece without leaving a mention behind: disabled
 * features are never referenced anywhere in the text, keeping the system
 * prompt lean. Deliberately pushes delegation hard: parents default to doing
 * work themselves, so the text calls out read-only research/inspection tasks
 * as ideal delegate candidates, explains the honest payoff (children run in
 * their own context and return only their final report, so raw material stays
 * out of the main context), names the classic rationalization ("I need to see
 * it myself to make the call") with the split-and-delegate recipe that
 * answers it, and ties the threshold to output volume (diffs, logs) so a
 * single bulky command counts as a delegate task too. The push is honest
 * mechanics, not hype: no identity or capability claims the code cannot back
 * up (no "orchestrator" role, no "smarter model", no parallel-execution
 * promise — the delegate lock serializes children, the local model server is
 * single-slot). The closing frames the parent's context as a budget that
 * reading inline spends, so the parent trades raw material for the decisions
 * and momentum it actually wants — a tradeoff, not just a list of noble
 * activities.
 */

/** First sentence, batching-aware ("one or more" vs. a single task). */
const PREAMBLE_BATCH =
    "Delegate one or more focused, self-contained tasks to a child agent (subagent) that runs hands-free and returns only its final response.";
const PREAMBLE_SINGLE =
    "Delegate a focused, self-contained task to a child agent (subagent) that runs hands-free and returns only its final response.";

/** The always-present body of the description. */
const DELEGATE_CORE =
    " Prefer delegating over doing work yourself: children run in their own context and return only their final report, so the raw material stays out of your main context. Small is fine: if you are about to read more than one file, do a search, trace logic across a few modules, or pull output that would fill more than a screen (diffs, logs, command output), THAT IS A DELEGATE TASK — 'it's just a quick look' is the classic case for handing off, not doing inline. If you catch yourself thinking 'I need to see it myself to make the call' — that is exactly when to delegate: split the work into areas, send one child per area, and synthesize their findings. In particular, research, investigation, code/file reading, verification, review, and other read-only work are IDEAL delegate candidates.";

/**
 * The read-only clause, kept only for the one state that genuinely needs a
 * mention in the tool description: config.read_only off with
 * read_only_default on — children are always sandboxed, so the description
 * states that. It never mentions the absent parameter: the agent doesn't
 * need to be told about parameters that don't exist. Every other state
 * leaves the read-only guidance to the read_only parameter description
 * (or, when the parameter is absent, to silence: a read-only parent just
 * gets no mention).
 */
const READONLY_CLAUSE_CONFIG_FORCED =
    " Delegated children always run in a read-only sandbox. Do not hesitate to hand off inspection work instead of grepping/reading/reviewing it all yourself.";

const DELEGATE_CLOSING = " Do not overthink before delegating, the subagent will figure it out. ALWAYS use the delegate tool when possible: your context is a budget that reading inline spends for the rest of the session, so spend it on decisions and driving the work forward instead of on holding raw material. Delegation is what keeps the raw material out of your budget.";

/**
 * Builds the tool description for the given config.
 *
 * Disabled features are simply never mentioned: the tool definition stays
 * lean, and the agent has no reason to be aware of capabilities it cannot
 * use. (The config is taken in full so future toggles can shape the
 * description without another signature change.) The read-only guidance
 * lives in the read_only parameter description; the only description-level
 * clause is the config-forced one (children always sandboxed).
 */
export function buildDelegateDescription(config: DelegateConfig): string {
    const readOnlyClause = !config.read_only && config.read_only_default ? READONLY_CLAUSE_CONFIG_FORCED : "";
    const preamble = config.batching ? PREAMBLE_BATCH : PREAMBLE_SINGLE;

    return (
        preamble +
        DELEGATE_CORE +
        readOnlyClause +
        DELEGATE_CLOSING
    );
}

/**
 * Parameter schema for the delegate tool. Every toggle drops its parameter
 * from the schema entirely (and nothing in the definition references it):
 *
 * - task is an array only while batching is enabled; otherwise it is a plain
 *   string.
 * - fork only when config.fork.
 * - chain only while both batching and config.chain are enabled (chain
 *   without batching has no meaning).
 * - context only when config.context (the description adapts to batching
 *   on/off).
 * - read_only only when the parent process still has write/edit AND
 *   config.read_only: a read-only parent (launched with --exclude-tools
 *   write,edit or --no-tools, e.g. the pi-readonly desktop launcher) has
 *   nothing to sandbox the child against, and a disabled read_only feature
 *   lets read_only_default decide instead.
 */
export function buildDelegateParameters(includeReadOnly: boolean, config: DelegateConfig) {
    const taskItemDescription =
        "Clear, self-contained instructions for what the delegated agent should accomplish and report back.";
    const properties: Record<string, any> = {};

    if (config.batching) {
        properties.task = Type.Array(
            Type.String({ description: taskItemDescription }),
            {
                minItems: 1,
                maxItems: MAX_BATCH_TASKS,
                description: config.context
                    ? "One task, or several independent tasks sharing the same context — pass them all in one call as an array; they run one after another and every result comes back together, so the shared context is written once instead of repeated per call. A bare string is accepted for a single task."
                    : "One task, or several independent tasks — pass them all in one call as an array; they run one after another and every result comes back together. A bare string is accepted for a single task.",
            }
        );
    } else {
        properties.task = Type.String({ description: taskItemDescription });
    }

    if (config.fork) {
        properties.fork = Type.Optional(
            Type.Boolean({
                default: false,
                description:
                    "True to fork the current conversation branch to the child; false (default) to start with a fresh, empty context.",
            })
        );
    }

    if (config.batching && config.chain) {
        properties.chain = Type.Optional(
            Type.Boolean({
                default: false,
                description:
                    "Chain mode for multi-task batches: when true, tasks run sequentially and each task after the first receives the final response of the immediately preceding task in its prompt, so later tasks can build on earlier results (a relay). Only meaningful with an array of tasks; ignored for a single task. If the preceding task failed there is no response to pass, and the batch continues.",
            })
        );
    }

    if (config.context) {
        properties.context = Type.Optional(
            Type.String({
                description: config.batching
                    ? "Optional general instructions, extra constraints, file paths, or focus notes for the delegate. Efficiently shared for all tasks in this call."
                    : "Optional general instructions, extra constraints, file paths, or focus notes for the delegate.",
            })
        );
    }

    if (includeReadOnly && config.read_only) {
        properties.read_only = Type.Optional(
            Type.Boolean({
                default: config.read_only_default,
                description: config.read_only_default
                    ? "True to run the child in a bubblewrap sandbox with the filesystem mounted read-only (only ~/.pi and /tmp writable). Children are read-only by default — pass false only when the child truly needs to write files. Do not hesitate to hand off inspection work instead of grepping/reading it all in the parent."
                    : "True to run the child in a bubblewrap sandbox with the filesystem mounted read-only (only ~/.pi and /tmp writable). Use this LIBERALLY for any inspection, research, analysis, or verification task that must not modify anything — reading code, grepping, checking docs, verifying behavior, summarizing files. Read-only children are cheap and safe — do not hesitate to hand off inspection work instead of grepping/reading it all in the parent.",
            })
        );
    }

    return Type.Object(properties);
}

/**
 * Prepended to the prompt of a context-inheriting child. Such a child still has
 * the `delegate` tool registered (to keep the prompt prefix KV-cache-stable) and
 * may see the parent's messages about delegating, so we tell it up front that the
 * tool is disabled here and it must finish the task directly instead of delegating
 * again.
 */
export const SUBAGENT_CHILD_NOTICE =
    "Note: You are now running as a subagent - this session is a child of a parent conversation. " +
    "You are not allowed to call the `delegate` tool; any call to it will be rejected. " +
    "Do not delegate to further sub-agents - complete the task directly yourself.";

/**
 * Prepended to every child prompt. Tells the child it is a subagent whose final
 * response goes back to the parent, and that it should report back (rather than
 * push through) if it gets stuck or finds something unexpected.
 */
export const SUBAGENT_BLURB =
    "You are a subagent: you were spawned to handle a single focused task. Your final response - and only your final response - is returned to the parent agent; intermediate messages and progress notes are not seen by the parent, so put everything the parent needs into that one final response. " +
    "If you run into any issues, get stuck, or come across something unexpected or concerning, do not push through or guess - stop and report back to the parent with your findings, concerns, and the current state of what you have done.";

/**
 * Read-only sandbox note for the child prompt. `excludeTools` reflects whether
 * write/edit were actually stripped from the child's toolset (fresh read-only
 * children, and forks of a read-only parent). Forks of a writable parent keep
 * them registered for prompt-cache stability, so there the note tells the child
 * the tools exist but writes outside the writable paths fail with EROFS.
 */
export function readonlyNote(excludeTools: boolean): string {
    const toolLine = excludeTools
    ? "" //"The write and edit tools are excluded from your toolset."
    : "The write and edit tools may appear in your toolset, but writes outside those paths fail with EROFS — don't attempt them.";
    return "Note: you are running in a read-only sandbox (bubblewrap). The entire filesystem is read-only except ~/.pi and /tmp. " +
    toolLine + " " +
    "Inspect and analyze only, and report back instead of trying to push changes through.";
}

/**
 * Builds the child prompt from one task and the optional shared extra context. A
 * subagent blurb is always prepended. When `inherit` is true the child inherits
 * the parent's context (and the delegate tool), so an additional notice is
 * prepended telling it not to delegate further.
 *
 * `excludeTools` mirrors the child's actual toolset (see buildChildSpawnPlan):
 * write/edit are dropped for fresh read-only children and for forks of a
 * read-only parent, so the sandbox note is worded to match.
 *
 * `chainedResults` is set in chain mode for every task after the first: the
 * final response of the immediately preceding task in the chain, appended
 * after the shared context so the child can build on it.
 */
export function buildPrompt(task: string, context: string | undefined, inherit: boolean, readOnly: boolean, excludeTools: boolean, chainedResults?: string): string {
    let body = task;
    if (context) body += `\n\nAdditional context:\n${context}`;
    if (chainedResults) {
        body += `\n\nResponse of the preceding task in this chained run (use it as input where relevant — your task builds on it):\n${chainedResults}`;
    }
    const withBlurb = `${SUBAGENT_BLURB}\n\n${body}`;
    const withReadOnly = readOnly ? `${readonlyNote(excludeTools)}\n\n${withBlurb}` : withBlurb;
    return inherit ? `${SUBAGENT_CHILD_NOTICE}\n\n${withReadOnly}` : withReadOnly;
}