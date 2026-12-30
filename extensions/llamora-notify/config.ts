import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { getAgentDir } from "@earendil-works/pi-coding-agent";

/**
 * Per-installation configuration for the llamora-notify extension.
 *
 * The config file is `llamora-notify.json` in the agent directory (normally
 * `~/.pi/agent/llamora-notify.json`), following the same convention as
 * llamora-delegate.json / pi-tuck. On first load it is auto-created as an
 * empty JSON object (`{}`): the file exists so the toggles are discoverable
 * and editable, but no values are written — every missing key falls back to
 * the current defaults on each load, so a later release changing a default
 * reaches users instead of pinning them to the defaults of the day.
 * The RPM never ships it and pi-config-sync only manages its own generated
 * files plus the extensions/ subtree, so a user's edits survive every sync.
 *
 * Schema (all booleans, all optional — anything missing keeps its default;
 * values shown are the current defaults):
 *   {
 *     "notifications": true,
 *     "progress": true
 *   }
 *
 *   notifications — desktop notifications ("Pi agent finished" on a clean
 *     settle). When false the extension never calls notify-send; everything
 *     else (the progress bar) keeps working.
 *   progress — the ConEmu/Konsole OSC 9;4 terminal progress bar (context-
 *     window usage). When false no OSC sequences are written at all; the
 *     desktop notification keeps working.
 *
 * The two toggles are independent: either feature can be disabled on its
 * own, and disabling both makes the extension fully inert (it still loads
 * and registers nothing observable).
 *
 * The config is read once at extension load; apply changes with /reload or
 * by restarting pi.
 */

export interface NotifyConfig {
    /** Desktop notifications ("Pi agent finished" on clean settle). Default true. */
    notifications: boolean;
    /** Terminal progress bar (OSC 9;4 context-usage tracking). Default true. */
    progress: boolean;
}

const DEFAULTS: NotifyConfig = {
    notifications: true,
    progress: true,
};

/** Every config field; used to validate each key individually. */
const FIELDS = ["notifications", "progress"] as const satisfies readonly (keyof NotifyConfig)[];

export function notifyConfigPath(): string {
    return join(getAgentDir(), "llamora-notify.json");
}

export function loadNotifyConfig(): NotifyConfig {
    const path = notifyConfigPath();
    let raw: string;
    try {
        raw = readFileSync(path, "utf8");
    } catch (err: any) {
        if (err?.code !== "ENOENT") {
            console.error(
                `llamora-notify: could not read ${path} (${err?.message ?? err}); using defaults`,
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
            console.error(`llamora-notify: ${path} is not a JSON object; using defaults`);
            return { ...DEFAULTS };
        }
        // Per-field validation: a bad value falls back to its own default
        // instead of discarding the whole file.
        const config: NotifyConfig = { ...DEFAULTS };
        for (const field of FIELDS) {
            const value = (parsed as Record<string, unknown>)[field];
            if (value === undefined) continue;
            if (typeof value !== "boolean") {
                console.error(
                    `llamora-notify: ${path} "${field}" must be a boolean; using the default (${DEFAULTS[field]})`,
                );
                continue;
            }
            config[field] = value;
        }
        return config;
    } catch (err: any) {
        console.error(
            `llamora-notify: invalid JSON in ${path} (${err?.message ?? err}); using defaults`,
        );
    }
    return { ...DEFAULTS };
}
