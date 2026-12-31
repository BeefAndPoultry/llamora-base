import type { ExtensionContext } from "@earendil-works/pi-coding-agent";

/**
 * Shared type definitions for the delegate extension.
 *
 * Every module in this directory imports its types from here, so the data
 * contract between the entry point (index.ts) and the helper modules lives in
 * exactly one place. Types are structural; pi's jiti loader strips them at
 * load time without type-checking.
 */

/**
 * Per-installation configuration (llamora-delegate.json). Every field is a
 * feature toggle (boolean) with a default; see config.ts for the loading and
 * validation rules. Disabled features are omitted from the tool definition
 * entirely — the agent has no reason to be aware of them.
 */
export interface DelegateConfig {
	/** Whether the fork feature is enabled. Defaults to false. */
	fork: boolean;
	/**
	 * Whether the read_only parameter is exposed on the tool. When false the
	 * parameter is dropped from the schema and read_only_default decides
	 * whether children are sandboxed. Defaults to false.
	 */
	read_only: boolean;
	/**
	 * Whether children are read-only by default: the default of the read_only
	 * parameter when it is exposed, and the forced state of every subagent
	 * when the parameter is disabled. Defaults to true.
	 */
	read_only_default: boolean;
	/** Whether tasks may be passed as a batch array. Defaults to true. */
	batching: boolean;
	/**
	 * Whether chain mode (each task receives the previous response) is
	 * enabled. Only meaningful while batching is enabled. Defaults to false.
	 */
	chain: boolean;
	/**
	 * Whether the shared `context` parameter is exposed. With batching
	 * disabled it would duplicate `task`, so it is usually disabled there.
	 * Defaults to true.
	 */
	context: boolean;
}

/**
 * Maximum number of tasks a single delegate call may carry. pi's argument
 * validation does not run TypeBox refinements, so the cap is enforced in the
 * tool's execute() (index.ts). It lives here — the shared data contract — so
 * the schema (definition.ts), the tool, and its guard draw from one source of
 * truth, and definition.ts never needs to import core.ts for it (core.ts
 * imports definition.ts for buildPrompt; importing the other way would keep
 * that module cycle alive).
 */
export const MAX_BATCH_TASKS = 20;

/** Parameters accepted by the `delegate` tool call. */
export interface DelegateParams {
	/** One task, or several independent tasks sharing the same `context`. */
	task: string | string[];
	/**
	 * Fork the current conversation branch to the child. Only meaningful when
	 * the fork feature is enabled in llamora-delegate.json; when disabled the
	 * parameter is omitted from the tool schema and a passed `fork: true` is
	 * ignored.
	 */
	fork?: boolean;
	context?: string;
	read_only?: boolean;
	/**
	 * Chain mode: when true, batch tasks run sequentially and every task after
	 * the first receives the final response of the immediately preceding task
	 * in its prompt, forming a relay. Ignored for single-task calls.
	 */
	chain?: boolean;
}

/** Result of a completed delegate run: the child's final assistant text. */
export interface DelegateRunResult {
	content: Array<{ type: "text"; text: string }>;
	details: { delegateId?: string; delegateIds?: string[] };
	isError?: boolean;
}

/** Everything `runChildProcess` needs to spawn and stream one child. */
export interface RunChildOptions {
	childCommand: string;
	childArgs: string[];
	cwd: string;
	env: NodeJS.ProcessEnv;
	signal?: AbortSignal;
	onLog?: (line: string) => void;
	onStreamText?: (chunk: string) => void;
	onUpdate?: (update: any) => void;
}

/** Dependencies injected into the TUI overlay component factory. */
export interface DelegateOverlayDeps {
	tui: any;
	theme: any;
	done: (...args: any[]) => void;
	task: string;
	inheritContext: boolean;
	childCommand: string;
	childArgs: string[];
	cwd: string;
	childEnv: NodeJS.ProcessEnv;
	signal?: AbortSignal;
	onUpdate?: (update: any) => void;
}

/** A snapshot of the child's session file plus its cleanup hook. */
export interface DelegateSession {
	delegateId: string;
	sessionPath: string;
	cleanup: () => void;
}

/** The argv used to launch the child pi process (optionally bwrap-wrapped). */
export interface ChildSpawnPlan {
	childCommand: string;
	childArgs: string[];
}

/** Everything `runDelegateChild` needs to run one serialized child. */
export interface RunDelegateOptions {
	task: string;
	inheritContext: boolean;
	childCommand: string;
	childArgs: string[];
	childEnv: NodeJS.ProcessEnv;
	signal?: AbortSignal;
	onUpdate?: (update: any) => void;
	ctx: ExtensionContext;
}