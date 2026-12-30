/**
 * Definition-surface tests for the delegate tool (see AGENTS.md → Testing).
 *
 * The core helper, testToolDefinitions(forcedConfigs, checker), builds every
 * permutation of the six config toggles (plus the parent read-only state,
 * which is not a config key but shapes the schema the same way) that matches
 * forcedConfigs, and runs the checker on each resulting
 * (description, params) pair. A checker returns false — or throws — to fail
 * the permutation.
 *
 * Run via ./run-tests.sh (syncs the repo sources into the probe scaffold and
 * executes this file), or manually from any directory whose node_modules can
 * resolve @sinclair/typebox:
 *
 *     node test-definitions.ts
 *
 * Exit code: 0 = every test passed, 1 = at least one failure.
 */

import { buildDelegateDescription, buildDelegateParameters } from "./definition.ts";
import type { DelegateConfig } from "./types.ts";

const CONFIG_KEYS = ["fork", "read_only", "read_only_default", "batching", "chain", "context"] as const;
type ConfigKey = (typeof CONFIG_KEYS)[number];

/** Forced states for a test: free keys take both values across permutations.
 *  `parentReadOnly` is the parent session's read-only state (not a config
 *  key) and can be forced like any other. */
interface ForcedStates extends Partial<Record<ConfigKey, boolean>> {
	parentReadOnly?: boolean;
}

/** One concrete permutation: a full config plus the parent's state. */
interface Permutation {
	config: DelegateConfig;
	parentReadOnly: boolean;
}

/** Inspects one permutation's assembled definition surface. `params` is the
 *  JSON-schema `properties` object (description texts included). Return
 *  false — or throw — to fail the permutation. */
type Checker = (description: string, params: Record<string, any>, p: Permutation) => boolean | void;

let failures = 0;
let totalRuns = 0;
let testCount = 0;

function fmtConfig(config: Record<string, boolean>): string {
	return CONFIG_KEYS.map((k) => `${k}:${config[k] ? "1" : "0"}`).join(" ");
}

/**
 * Runs `checker` on every permutation matching `forcedStates` and prints one
 * PASS/FAIL line. On failure, the offending config and the full description
 * are printed for debugging.
 */
function testToolDefinitions(forcedStates: ForcedStates, checker: Checker, name: string): void {
	testCount++;
	const freeKeys = CONFIG_KEYS.filter((k) => !(k in forcedStates));
	const parentReadOnlyValues = forcedStates.parentReadOnly === undefined ? [false, true] : [forcedStates.parentReadOnly];
	const runs = parentReadOnlyValues.length * 2 ** freeKeys.length;
	totalRuns += runs;
	const before = failures;

	for (const parentReadOnly of parentReadOnlyValues) {
		for (let mask = 0; mask < 2 ** freeKeys.length; mask++) {
			const config: Record<string, boolean> = {};
			for (const k of CONFIG_KEYS) {
				config[k] = k in forcedStates ? forcedStates[k]! : Boolean(mask & (1 << freeKeys.indexOf(k)));
			}

			const description = buildDelegateDescription(config as unknown as DelegateConfig);
			const schema = JSON.parse(JSON.stringify(buildDelegateParameters(!parentReadOnly, config as unknown as DelegateConfig)));
			const params = (schema.properties ?? {}) as Record<string, any>;

			let ok = true;
			let why = "checker returned false";
			try {
				if (checker(description, params, { config: config as unknown as DelegateConfig, parentReadOnly }) === false) {
					ok = false;
				}
			} catch (err) {
				why = err instanceof Error ? err.message : String(err);
				ok = false;
			}

			if (!ok) {
				failures++;
				console.log(`FAIL ${name}`);
				console.log(`  config=${fmtConfig(config)} parentReadOnly=${parentReadOnly} — ${why}`);
				console.log(`  description: ${description}`);
			}
		}
	}

	if (failures === before) {
		console.log(`PASS ${name} (${runs} permutation${runs === 1 ? "" : "s"})`);
	}
}

// ---------------------------------------------------------------------------
// Schema invariants: each parameter appears exactly when its feature is on.
// ---------------------------------------------------------------------------

testToolDefinitions({}, (_d, p, i) => ("fork" in p) === i.config.fork, "fork param exists iff config.fork");

testToolDefinitions({}, (_d, p, i) => ("read_only" in p) === (!i.parentReadOnly && i.config.read_only), "read_only param exists iff writable parent && config.read_only");

testToolDefinitions({}, (_d, p, i) => ("chain" in p) === (i.config.batching && i.config.chain), "chain param exists iff batching && chain");

testToolDefinitions({}, (_d, p, i) => ("context" in p) === i.config.context, "context param exists iff config.context");

testToolDefinitions(
	{},
	(_d, p, i) =>
		i.config.batching
			? p.task?.type === "array" && p.task.items?.type === "string" && p.task.minItems === 1
			: p.task?.type === "string",
	"task is an array (minItems 1) iff batching, else a plain string",
);

// ---------------------------------------------------------------------------
// "Disabled features act like they never existed": no mentions in the tool
// description when a feature is off.
// ---------------------------------------------------------------------------

testToolDefinitions({ fork: false }, (d) => !/fork/i.test(d), "fork off: never mentioned in the description");

testToolDefinitions({ batching: false }, (d) => !/batch|array/i.test(d), "batching off: never mentioned in the description");

testToolDefinitions({ chain: false }, (d) => !/chain|relay/i.test(d), "chain off: never mentioned in the description");

// The context parameter's phrasing is the only "context-feature" language;
// the word "context" itself appears in the core pitch ("keeps the main
// context lean"), so check the parameter-specific phrases instead.
testToolDefinitions({ context: false }, (d) => !/shared for all tasks|focus notes/i.test(d), "context off: never mentioned in the description");

// ---------------------------------------------------------------------------
// Disabled features are absent from the schema (and take no chain with them).
// ---------------------------------------------------------------------------

testToolDefinitions({ fork: false }, (_d, p) => !("fork" in p), "fork off: absent from the schema");

testToolDefinitions({ read_only: false }, (_d, p) => !("read_only" in p), "read_only off: absent from the schema");

testToolDefinitions({ context: false }, (_d, p) => !("context" in p), "context off: absent from the schema");

testToolDefinitions({ chain: false }, (_d, p) => !("chain" in p), "chain off: absent from the schema");

testToolDefinitions({ batching: false }, (_d, p) => !("chain" in p), "batching off: chain absent too");

// ---------------------------------------------------------------------------
// Read-only surface: the description only speaks about read-only children in
// the config-forced state (children always sandboxed, no parameter to pass);
// every other state leaves the guidance to the read_only parameter description
// (or to silence, when the parameter is absent).
// ---------------------------------------------------------------------------

testToolDefinitions(
	{ parentReadOnly: true },
	(d) => !/Pass read_only/.test(d) && !/This session/.test(d),
	"read-only parent: no parameter instruction, no parent-forced clause",
);

testToolDefinitions(
	{ read_only: true },
	(d) => !/read_only/.test(d),
	"read_only on: no read-only clause in the description (guidance lives in the parameter)",
);

testToolDefinitions(
	{ read_only: true, read_only_default: false, parentReadOnly: false },
	(_d, p) => /LIBERALLY/i.test(p.read_only?.description ?? "") && /do not hesitate to hand off inspection work/i.test(p.read_only?.description ?? ""),
	"read_only param, default off: opt-in encouragement in the parameter description",
);

testToolDefinitions(
	{ read_only: true, read_only_default: true, parentReadOnly: false },
	(_d, p) => /read-only by default/i.test(p.read_only?.description ?? "") && /do not hesitate to hand off inspection work/i.test(p.read_only?.description ?? ""),
	"read_only param, default on: opt-out note in the parameter description",
);

testToolDefinitions(
	{ read_only: false, read_only_default: false, parentReadOnly: false },
	(d) => !/read_only/.test(d),
	"read_only off, default off: zero parameter mentions",
);

testToolDefinitions(
	{ read_only: false, read_only_default: true },
	(d) => /always run in a read-only sandbox/.test(d) && !/read_only/.test(d),
	"read_only off, default on: config-forced clause, absent parameter never mentioned",
);

// ---------------------------------------------------------------------------
// Sanity: the core pitch and the task parameter are always present.
// ---------------------------------------------------------------------------

testToolDefinitions({}, (d, p) => d.includes("hands-free") && d.length > 200 && typeof p.task === "object", "core pitch and task always present");

// The anti-rationalization clauses are the load-bearing push: the honest
// mechanics (children run in their own context, return only their report),
// the named rationalization with its split-and-delegate recipe, and the
// output-volume threshold (a single bulky command counts as a delegate
// task). They must survive every config permutation — a future fragment
// edit that drops one silently would undo the push.
testToolDefinitions(
	{},
	(d) =>
		d.includes("children run in their own context") &&
		d.includes("I need to see it myself to make the call") &&
		d.includes("split the work into areas") &&
		d.includes("fill more than a screen"),
	"anti-rationalization clauses always present (own-context mechanics, named rationalization, split recipe, output-volume threshold)",
);

// The push must stay honest: no identity or capability claims the code
// cannot back up. "You are an orchestrator" (an identity the parent does
// not exclusively hold), "the subagent uses a smarter model" (same model
// as the parent), and parallel-execution promises (the delegate lock
// serializes children; the local model server is single-slot) are all
// forbidden in every permutation.
testToolDefinitions(
	{},
	(d) => !/orchestrator/i.test(d) && !/smarter model/i.test(d) && !/in parallel/i.test(d),
	"no false claims: orchestrator identity, smarter-model capability, parallel execution",
);

// The same forbidden phrases must not appear in any parameter description
// either (the schema is part of what the model reads).
testToolDefinitions(
	{},
	(_d, p) => {
		const texts: string[] = [];
		const walk = (node: any) => {
			if (!node || typeof node !== "object") return;
			if (typeof node.description === "string") texts.push(node.description);
			for (const v of Object.values(node)) walk(v);
		};
		walk(p);
		return texts.every((t) => !/orchestrator|smarter model|in parallel/i.test(t));
	},
	"no false claims in parameter descriptions",
);

// ---------------------------------------------------------------------------

console.log(`\n${failures === 0 ? "ALL PASS" : "FAILURES"}: ${totalRuns} permutation runs across ${testCount} tests, ${failures} failing`);
process.exit(failures === 0 ? 0 : 1);
