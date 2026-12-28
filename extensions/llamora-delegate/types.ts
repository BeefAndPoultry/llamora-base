import type { ExtensionContext } from "@earendil-works/pi-coding-agent";

/**
 * Shared type definitions for the delegate extension.
 *
 * Every module in this directory imports its types from here, so the data
 * contract between the entry point (index.ts) and the helper modules lives in
 * exactly one place. Types are structural; pi's jiti loader strips them at
 * load time without type-checking.
 */

/** Parameters accepted by the `delegate` tool call. */
export interface DelegateParams {
	task: string;
	fork?: boolean;
	context?: string;
	read_only?: boolean;
}

/** Result of a completed delegate run: the child's final assistant text. */
export interface DelegateRunResult {
	content: Array<{ type: "text"; text: string }>;
	details: { delegateId: string };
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