import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { homedir } from "node:os";
import type { ChildSpawnPlan } from "./types.ts";

/**
 * Mirrors pi's own tool-name matcher (exact names plus `*` globs) so an argv
 * scan agrees with how --exclude-tools is actually applied.
 */
export function toolEntryMatches(entry: string, name: string): boolean {
    if (!entry.includes("*")) return entry === name;
    const source = entry
        .split("*")
        .map((part) => part.replace(/[.+?^${}()|[\]\\]/g, "\\$&"))
        .join(".*");
    return new RegExp(`^${source}$`).test(name);
}

/**
 * True when this pi process was started without both write and edit — e.g.
 * the read-only desktop launcher (`pi --exclude-tools write,edit`) or
 * `pi --no-tools`.
 *
 * Why argv and not pi.getActiveTools(): extensions load before the runtime is
 * initialized, and getActiveTools() throws "Action methods cannot be called
 * during extension loading". The launch argv is available immediately and is
 * the authoritative record of what was excluded at startup. Runtime tool
 * changes (setActiveTools) are not reflected here — best-effort by design.
 */
export function parentLacksWriteAndEdit(argv: readonly string[] = process.argv): boolean {
    if (argv.includes("--no-tools") || argv.includes("-nt")) return true;

    const excluded: string[] = [];
    for (let i = 0; i < argv.length; i++) {
        if (argv[i] === "--exclude-tools" || argv[i] === "-xt") {
            const value = argv[i + 1];
            if (value !== undefined) {
                for (const entry of value.split(",")) {
                    const trimmed = entry.trim();
                    if (trimmed) excluded.push(trimmed);
                }
            }
        }
    }
    return (
        excluded.some((entry) => toolEntryMatches(entry, "write")) &&
        excluded.some((entry) => toolEntryMatches(entry, "edit"))
    );
}

/**
 * Creates the tmpfs mount-point dirs the bwrap sandbox shadows (~/.ssh and
 * ~/.gnupg) at mode 0700. bwrap refuses to create missing mount points, so
 * these must exist before the sandbox is launched.
 */
export function ensureSandboxMountPoints(): void {
    for (const dir of [join(homedir(), ".ssh"), join(homedir(), ".gnupg")]) {
        try {
            mkdirSync(dir, { recursive: true, mode: 0o700 });
        } catch {
            // Best effort; bwrap will report if it truly can't mount.
        }
    }
}

/**
 * Builds the argv that launches the child pi process. Plain mode spawns `pi`
 * directly; read_only mode with a WRITABLE parent wraps it in bubblewrap:
 *
 * - host root mounted read-only (`--ro-bind / /`)
 * - ~/.pi bind-mounted writable (agent config)
 * - ~/.ssh and ~/.gnupg shadowed by empty tmpfs so the child can't touch secrets
 * - /tmp bind-mounted from the host (shared scratch space: the child can leave
 *   scripts/artifacts for the parent, and its session file survives the sandbox)
 * - private /dev and /proc, its own PID namespace, and die-with-parent so an
 *   aborted parent can't leak the sandbox
 *
 * When the parent is ALREADY read-only (the read-only desktop launcher runs pi
 * inside bwrap), the child INHERITS that sandbox across fork/exec, so no second
 * bwrap is needed — it only needs --exclude-tools write,edit so the fresh pi
 * process doesn't regain the tools.
 *
 * Tool availability (the `excludeTools` flag): fresh read_only children drop
 * write/edit. Forks of a WRITABLE parent keep them registered (like forks keep
 * the non-functional delegate tool) so the child's tool list — and thus the
 * KV-cacheable prompt prefix — matches the parent's; the read-only mount is what
 * actually enforces the sandbox, and write/edit calls on read-only paths fail
 * with EROFS anyway. Forks of a READ-ONLY parent drop them, matching the parent's
 * own tool list (again for KV-cache stability).
 */
export function buildChildSpawnPlan(opts: {
    readOnly: boolean;
    parentReadOnly: boolean;
    excludeTools: boolean;
    sessionPath: string;
    prompt: string;
}): ChildSpawnPlan {
    const { readOnly, parentReadOnly, excludeTools, sessionPath, prompt } = opts;

    const piArgs = [
        "--session",
        sessionPath,
        "--mode",
        "json",
        ...(excludeTools ? ["--exclude-tools", "write,edit"] : []),
        "-p",
        prompt,
    ];

    // A read-only parent already runs inside bwrap; the child inherits that
    // sandbox, so wrapping it in a second one would be redundant.
    if (!readOnly || parentReadOnly) {
        return { childCommand: "pi", childArgs: piArgs };
    }

    ensureSandboxMountPoints();
    return {
        childCommand: "bwrap",
        childArgs: [
            "--ro-bind", "/", "/",
            "--bind", join(homedir(), ".pi"), join(homedir(), ".pi"),
            "--tmpfs", join(homedir(), ".ssh"),
            "--tmpfs", join(homedir(), ".gnupg"),
            "--dev", "/dev",
            "--proc", "/proc",
            "--bind", "/tmp", "/tmp",
            "--unshare-pid",
            "--die-with-parent",
            "pi",
            ...piArgs,
        ],
    };
}

/**
 * Environment for the child process: inherits the parent's environment plus
 * the delegate recursion/context markers.
 */
export function buildChildEnv(inheritContext: boolean): NodeJS.ProcessEnv {
    return {
        ...process.env,
        PI_DELEGATE_DEPTH: String(Number(process.env.PI_DELEGATE_DEPTH ?? "0") + 1),
        PI_DELEGATE_CONTEXT: String(inheritContext),
    };
}