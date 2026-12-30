# AGENTS.md — llamora-delegate

Guidance for contributors and AI agents working on the `llamora-delegate` pi
extension. The authoritative source of truth is the code — if this file and
the code drift, trust the code and update this file.

## What this is

A pi extension that gives the agent a `delegate` tool (plus the
`/delegate`, `/delegate-fork`, `/delegate-ro` slash commands) for handing
focused work to child pi processes. Children can:

- run with **fresh context** (default) or **inherit the current conversation
  branch** (`fork: true`, spawns via the conversation branch),
- run **read-only** (bwrap sandbox),
- run as a **batch** of independent tasks sharing one `context` preamble, or
  **chained** sequentially (each task receives the previous response),
- stream progress to the terminal (TUI overlay / progress lines).

Desktop notifications and terminal progress bars are handled by the separate
`llamora-notify` extension — this extension no longer emits any itself.

## Files

| File | Role |
| --- | --- |
| `index.ts` | Entry point: recursion guard, loads config, builds the tool definition, defensive param rewrites, registers commands. |
| `config.ts` | Loads/validates/seeds `~/.pi/agent/llamora-delegate.json`. |
| `definition.ts` | Builds the tool description (from config) + parameter schema (from config and the parent's read-only state), assembled from fragments. |
| `types.ts` | Shared types (`DelegateConfig`, `DelegateParams`, …) — the single data contract between modules. |
| `core.ts` | `runDelegateTask`: recursion guard, batch/chain/single dispatch, `read_only_default` enforcement. |
| `commands.ts` | Slash commands. Config-independent (see invariants). |
| `spawn.ts` | Child argv construction, bwrap read-only sandbox, `parentLacksWriteAndEdit()`. |
| `runner.ts`, `child.ts`, `session.ts` | Spawning/streaming the child process, session-file handling and cleanup. |
| `overlay.ts` | The TUI overlay component. |
| `test-definitions.ts` | Definition-surface tests: `testToolDefinitions(forcedConfigs, checker)` runs the checker on every config permutation matching `forcedConfigs` (free flags × both parent read-only states). |
| `run-tests.sh` | Syncs the repo's `*.ts` into the probe scaffold and runs `test-definitions.ts` (auto-installs the three runtime deps if the scaffold lacks them). |

## Configuration

`~/.pi/agent/llamora-delegate.json` — resolved via `getAgentDir()` (honours
`PI_CODING_AGENT_DIR`), **never** `__dirname` (the loader's location is not
the agent dir). On first load it is auto-seeded as an **empty object** (`{}`):
the file exists so the toggles are discoverable, but no values are written —
missing keys fall back to the current defaults on every load, so a later
release changing a default reaches users instead of pinning them to the
defaults of the day. A non-boolean value falls back **per field** with a
stderr warning (the file is not rejected wholesale); unknown keys are ignored.

| Key | Default | Effect |
| --- | --- | --- |
| `fork` | `false` | Expose the `fork` parameter. |
| `read_only` | `false` | Expose the `read_only` parameter. |
| `read_only_default` | `true` | Default of `read_only` when exposed; forced state of every child when `read_only` is disabled. |
| `batching` | `true` | `task` may be an array. |
| `chain` | `false` | Expose `chain` (relay mode; only meaningful with batching). |
| `context` | `true` | Expose the shared `context` parameter. |

The tool-definition surface (schema + description) is read once at extension
load — changes apply on `/reload` or a new pi session. The sandboxing policy
(`read_only_default`) is re-read on every run in `core.ts`, so it takes
effect immediately.

## Design invariants

- **Disabled features act like they never existed.** They are omitted from
  the parameter schema *and* never mentioned anywhere in the description — no
  "this feature is disabled" notes. The description is assembled from
  fragments in `definition.ts`; each toggle contributes/removes its clause.
  Feature-specific guidance lives in the **parameter description**, not the
  tool description (batching → `task` param, chain → `chain` param, the
  read-only push → `read_only` param), so the tool description only carries
  the core pitch — the one exception is the read-only clause for the
  config-forced state (children always sandboxed; the absent parameter is
  never mentioned).
- **The config wins over what the model sends.** `index.ts` defensively
  rewrites params before execution (stale habit or prompt injection):
  `fork: true` with fork disabled → ignored; `read_only` with the parameter
  disabled → `read_only_default` decides; an array `task` with batching
  disabled → single-element arrays are unwrapped, bigger ones are rejected;
  `chain`/`context` with those disabled → dropped.
- **Commands ignore the tool-definition shaping.** Every command mode stays
  available even when the corresponding feature is disabled for the tool
  (users may want a mode the model can't reach). The one exception is
  `read_only_default` — a system-wide sandboxing policy, enforced in
  `core.ts` for all paths including the commands.
- **A read-only parent stays read-only for children.** When the parent was
  launched without `write`/`edit` (`parentLacksWriteAndEdit()`: `--no-tools`
  or `-xt` excluding them), children are always read-only regardless of
  config, `read_only` drops from the schema, and the description stays
  silent about read-only (no clause). Resolution order:
  `params.read_only ?? (parentReadOnly || read_only_default)`.
- **Recursion guard:** fresh-context children skip registration entirely;
  context-inheriting children keep the tool registered (KV-cache friendly —
  the tool list matches the parent's prompt prefix) but `runDelegateTask`
  throws `DelegateRecursionError` if invoked.

## Deployment & testing

- **This repo is the source of truth; edit here, never in the live copy.**
  The RPM packages `extensions/*` into
  `/etc/skel/.pi/agent/extensions/`, and `pi-config-sync.py`'s
  `_sync_user_extensions` copies that tree into every user's
  `~/.pi/agent/extensions/` on every sync — **overwriting local edits** to
  packaged files. Users pick changes up on their next sync; there is no
  manual `cp` step. (This replaced an earlier world where the extension was
  hand-copied — the old "sync manually" instructions here are obsolete.)
- **The config file survives syncs:** it lives at the agent-dir root, and
  pi-config-sync only writes its own generated files (`auth.json`,
  `models.json`, `settings.json`) plus the `extensions/` subtree.
- **Definition tests:** `./run-tests.sh` — syncs the repo's `*.ts` into the
  probe scaffold (`/tmp/dtest`, override with `SCAFFOLD=...`) and runs
  `test-definitions.ts`. Each test forces some config flags and runs a
  checker over every matching permutation (free flags × parent read-only
  true/false), checking the description text, parameter presence, and
  parameter descriptions. The test chain value-imports three packages —
  `@sinclair/typebox` (definition.ts), `@earendil-works/pi-coding-agent`
  (config.ts, `getAgentDir`) and `@earendil-works/pi-tui` (overlay.ts via
  runner.ts); the runner installs any that are missing (type-only imports are
  stripped by node and need nothing). Exit 0 = all pass. Add tests by
  appending `testToolDefinitions(...)` calls to `test-definitions.ts`.
- **Spawn/scenario probing:** the scaffold's `node_modules` also carries
  `@earendil-works/pi-coding-agent` + `pi-tui`; `probe5.ts` / `run-scenarios.sh`
  (kept in `/tmp/dtest`) exercise spawning with `PI_CODING_AGENT_DIR` pointed
  at a temp dir containing a test config, including the read-only-parent
  variant via a `--no-tools` argv.
- **Smoke test:** `pi -p "Reply with exactly the word: ok"` from any cwd —
  exits 0 with `ok` means the extension loads cleanly in a real session.
