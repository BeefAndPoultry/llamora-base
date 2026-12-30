import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { getAgentDir } from "@earendil-works/pi-coding-agent";
import type { DelegateConfig } from "./types.ts";

/**
 * Per-installation configuration for the delegate extension.
 *
 * The config file is `llamora-delegate.json` in the agent directory (normally
 * `~/.pi/agent/llamora-delegate.json`), following the same convention pi-tuck
 * uses for its own settings. On first load it is auto-created as an empty
 * JSON object (`{}`): the file exists so the toggles are discoverable and
 * editable, but no values are written — every missing key falls back to the
 * current defaults on each load, so a later release changing a default
 * reaches users instead of pinning them to the defaults of the day.
 * The RPM never ships it and pi-config-sync only manages its own
 * generated files plus the extensions/ subtree, so a user's edits survive
 * every sync.
 *
 * Schema (all booleans, all optional — anything missing keeps its default;
 * values shown are the current defaults):
 *   {
 *     "fork": false,
 *     "read_only": false,
 *     "read_only_default": true,
 *     "batching": true,
 *     "chain": false,
 *     "context": true
 *   }
 *
 *   fork — the fork feature. When false the `fork` parameter is omitted from
 *     the tool definition, the description stays lean (disabled features are
 *     never mentioned), and a passed `fork: true` is ignored (defensive).
 *   read_only — exposes the read_only parameter on the tool. When false the
 *     parameter is dropped from the schema and read_only_default decides
 *     whether children are sandboxed.
 *   read_only_default — children are read-only by default: the default of the
 *     read_only parameter when it is exposed, and the forced state of every
 *     subagent when the parameter is disabled. A parent that itself runs
 *     read-only (no write/edit) always keeps children read-only regardless.
 *   batching — tasks may be passed as an array. When false `task` is a plain
 *     string and a passed array is rejected (single-element arrays are
 *     accepted).
 *   chain — chain mode for batches (each task receives the previous task's
 *     response). Only meaningful while batching is enabled; when either is
 *     off the `chain` parameter is dropped from the schema.
 *   context — exposes the shared `context` parameter. With batching disabled
 *     it would largely duplicate `task`, so it is usually disabled there.
 *
 * The /delegate* slash commands ignore the config entirely; they are the
 * human surface and keep every mode available. (read_only_default is the one
 * exception that reaches them: it is a system-wide sandboxing policy applied
 * in core.ts, not a tool-definition concern.)
 *
 * The tool-definition surface (schema + description) is read once at
 * extension load — apply changes with /reload or by restarting pi. The
 * runtime policy (read_only_default) is re-read on every run in core.ts, so
 * it takes effect immediately.
 */

const DEFAULTS: DelegateConfig = {
    fork: false,
    read_only: false,
    read_only_default: true,
    batching: true,
    chain: false,
    context: true,
};

/** Every config field; used to validate each key individually. */
const FIELDS = [
    "fork",
    "read_only",
    "read_only_default",
    "batching",
    "chain",
    "context",
] as const satisfies readonly (keyof DelegateConfig)[];

export function delegateConfigPath(): string {
    return join(getAgentDir(), "llamora-delegate.json");
}

export function loadDelegateConfig(): DelegateConfig {
    const path = delegateConfigPath();
    let raw: string;
    try {
        raw = readFileSync(path, "utf8");
    } catch (err: any) {
        if (err?.code !== "ENOENT") {
            console.error(
                `llamora-delegate: could not read ${path} (${err?.message ?? err}); using defaults`,
            );
            return { ...DEFAULTS };
        }
        // First run: seed the file so the toggles are discoverable and
        // editable. Deliberately an empty object, not the defaults: writing
        // them would pin this installation to the defaults of the day, and a
        // later release changing a default would never reach this user.
        // Missing keys fall back to DEFAULTS on every load.
        try {
            writeFileSync(path, "{}\n", { mode: 0o644 });
        } catch {
            // Best effort; the defaults still apply.
        }
        return { ...DEFAULTS };
    }
    try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
            console.error(`llamora-delegate: ${path} is not a JSON object; using defaults`);
            return { ...DEFAULTS };
        }
        // Per-field validation: a bad value falls back to its own default
        // instead of discarding the whole file.
        const config: DelegateConfig = { ...DEFAULTS };
        for (const field of FIELDS) {
            const value = (parsed as Record<string, unknown>)[field];
            if (value === undefined) continue;
            if (typeof value !== "boolean") {
                console.error(
                    `llamora-delegate: ${path} "${field}" must be a boolean; using the default (${DEFAULTS[field]})`,
                );
                continue;
            }
            config[field] = value;
        }
        return config;
    } catch (err: any) {
        console.error(
            `llamora-delegate: invalid JSON in ${path} (${err?.message ?? err}); using defaults`,
        );
    }
    return { ...DEFAULTS };
}
