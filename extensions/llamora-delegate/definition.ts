import { Type } from "@sinclair/typebox";
import type { DelegateParams } from "./types.ts";

/**
 * The delegate tool's definition surface: the tool description, the parameter
 * schema, and the child-prompt construction live together because they are
 * all "how the tool presents itself" — tuned in lockstep (e.g. the read_only
 * parameter, the description's push to use it, and the sandbox note).
 */

/**
 * Tool description shown to the model. Deliberately pushes delegation hard:
 * parents default to doing work themselves, so the text calls out read-only
 * research/inspection tasks as ideal delegate candidates.
 */
export const DELEGATE_DESCRIPTION =
    "Delegate a focused, self-contained task to a child agent (subagent) that runs hands-free and returns only its final response. Prefer delegating over doing the work yourself whenever a task is separable — this keeps the main context lean and lets the parent focus on planning and synthesis. Small is fine: if you are about to read more than one file, run more than one search, or trace logic across a few modules to answer a question, that is a delegate task — 'it's just a quick look' is the classic case for handing off, not doing inline. In particular, research, investigation, code/file reading, verification, and other read-only work are IDEAL delegate candidates: pass read_only: true for anything that must not modify files. Read-only children are cheap and safe, and using them liberally is explicitly encouraged — do not hesitate to hand off inspection work instead of grepping/reading it all in the parent. Do not overthink before delegating, the subagent will figure it out.";

/**
 * Same description for a read-only parent (launched with --exclude-tools
 * write,edit or --no-tools). The read_only parameter is dropped from the schema
 * in that case — the child is always read-only anyway — so this variant must
 * not mention it; instead it states that children run read-only by default.
 */
export const DELEGATE_DESCRIPTION_READONLY =
    "Delegate a focused, self-contained task to a child agent (subagent) that runs hands-free and returns only its final response. Prefer delegating over doing the work yourself whenever a task is separable — this keeps the main context lean and lets the parent focus on planning and synthesis. Small is fine: if you are about to read more than one file, run more than one search, or trace logic across a few modules to answer a question, that is a delegate task — 'it's just a quick look' is the classic case for handing off, not doing inline. In particular, research, investigation, code/file reading, verification, and other read-only work are IDEAL delegate candidates: this session already runs without write/edit tools, so delegated children run read-only by default — there is no read_only parameter to pass, and you cannot request a writable child. Do not hesitate to hand off inspection work instead of grepping/reading it all in the parent. Do not overthink before delegating, the subagent will figure it out.";

/**
 * Parameter schema for the delegate tool.
 *
 * read_only is only included when the parent process still has write/edit:
 * a read-only parent (launched with --exclude-tools write,edit or --no-tools,
 * e.g. the pi-readonly desktop launcher) has nothing to sandbox the child
 * against, so the parameter is dropped from the schema entirely.
 */
export function buildDelegateParameters(includeReadOnly: boolean) {
    return Type.Object({
        task: Type.String({
            description:
                "Clear, self-contained instructions for what the delegated agent should accomplish and report back. The child cannot see this conversation unless fork: true, so include every file path, constraint, and detail the child needs.",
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
        ...(includeReadOnly
            ? {
                  read_only: Type.Optional(
                      Type.Boolean({
                          default: false,
                          description:
                              "True to run the child in a bubblewrap sandbox with the filesystem mounted read-only (only ~/.pi and /tmp writable). Use this LIBERALLY for any inspection, research, analysis, or verification task that must not modify anything — reading code, grepping, checking docs, verifying behavior, summarizing files. Read-only children are cheap and safe; preferring them over doing the work in the parent context is explicitly encouraged.",
                      })
                  ),
              }
            : {}),
    });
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
 * Builds the child prompt from the delegate task and optional extra context. A
 * subagent blurb is always prepended. When `inherit` is true the child inherits
 * the parent's context (and the delegate tool), so an additional notice is
 * prepended telling it not to delegate further.
 *
 * `excludeTools` mirrors the child's actual toolset (see buildChildSpawnPlan):
 * write/edit are dropped for fresh read-only children and for forks of a
 * read-only parent, so the sandbox note is worded to match.
 */
export function buildPrompt(params: DelegateParams, inherit: boolean, readOnly: boolean, excludeTools: boolean): string {
    const body = params.context
    ? `${params.task}\n\nAdditional context:\n${params.context}`
    : params.task;
    const withBlurb = `${SUBAGENT_BLURB}\n\n${body}`;
    const withReadOnly = readOnly ? `${readonlyNote(excludeTools)}\n\n${withBlurb}` : withBlurb;
    return inherit ? `${SUBAGENT_CHILD_NOTICE}\n\n${withReadOnly}` : withReadOnly;
}