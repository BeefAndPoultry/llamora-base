# AGENTS.md — autocomplete-rs

Guidance for agents working in this directory.

## What this is

`autocomplete-rs` is a Rust port of [autocomplete.sh](https://github.com/closedloop-technologies/autocomplete-sh):
LLM-powered bash completion that suggests commands from a local OpenAI-compatible
server (in Llamora, the llama-server on `127.0.0.1:9931`) when regular file/command
completion finds no matches (double-TAB). It keeps autocomplete-sh's CLI, its
`~/.autocomplete/config` format, and its cache/log layout, so it is a drop-in
replacement.

It lives inside the `llamora-base` repo but is an independent Cargo crate — the
RPM spec builds it with cargo in `%build` and ships the resulting binary as
`/usr/libexec/llamora/autocomplete`.

## Layout

```text
├── Cargo.toml          # crate `autocomplete-rs`; binary name is `autocomplete`
├── Cargo.lock          # keep in sync; %build uses `cargo build --release --locked`
├── src/
│   ├── main.rs         # CLI dispatch + command flow (prompt -> provider -> cache)
│   ├── config.rs       # ~/.autocomplete/config parse/write, VERSION, defaults
│   ├── prompt.rs       # prompt templates (port of autocomplete.sh's prompts)
│   ├── providers.rs    # OpenAI-compatible chat/completions client (ureq)
│   ├── models.rs       # /v1/models listing
│   └── cache.rs        # MD5-hashed cache entries + log file
└── tests/
    └── e2e.sh          # end-to-end tests (see below)
```

No external crates beyond serde/serde_json/ureq/md5/regex/crossterm/rpassword —
keep dependencies minimal; the parent package builds offline-ish in Copr.

## Building

This dev machine has **no cargo RPM**; cargo comes from rustup:

```bash
cd ~/Documents/llamora-base/autocomplete-rs
~/.cargo/bin/cargo build --release        # or add ~/.cargo/bin to PATH first
```

The RPM `%build` runs `cargo build --release --locked`, so `Cargo.lock` must be
committed and consistent with `Cargo.toml` or the package build fails.

## Testing

```bash
tests/e2e.sh
```

- Builds release, then runs offline tests (CLI surface, prompt rendering, config
  handling, cache) with a fake `$HOME`.
- The live completion test hits `ACSH_TEST_ENDPOINT`
  (default `http://127.0.0.1:9931/v1/chat/completions`) with `ACSH_TEST_KEY`;
  it **skips with exit 0** when the server is unreachable.
- There are no `#[test]` unit tests — e2e.sh is the test suite; add cases there.

## Packaging integration (llamora-base)

- **Spec**: `llamora-base.spec` `%build` runs cargo in the unpacked tree;
  `%install` puts the binary at `/usr/libexec/llamora/autocomplete`. The MIT
  license text is `../data/autocomplete-rs-LICENSE` (`%license`).
- **Per-user install**: `scripts/pi-config-sync.py` (`sync_autocomplete()`)
  copies the binary to `~/.local/bin/autocomplete` (only when content differs,
  so upgrades propagate), merges `~/.autocomplete/config` (provider/endpoint/
  model/API key always refreshed from the live llama-server; user keys like
  `temperature` preserved; `timeout` seeded only when missing), and appends a
  marker-guarded `eval "$(autocomplete --shell-bash-hook)"` block to
  `~/.bashrc`.
- If you change the CLI or config format here, check that `pi-config-sync.py`
  and the parent repo's AGENTS.md still match.

## Completion-hook findings (from the numbering-bug investigation)

These are the behaviors that were non-obvious while debugging the suggestion
numbering bug; they explain the hook's design and the testing traps around it.

**How the hook decides when to call the LLM** (`bash_hook()` in `src/main.rs`):
- `_autocomplete` is registered as the *default* completion
  (`complete -D -E -F _autocomplete -o nospace`), so it runs for any command
  without a more specific completion.
- **Single TAB** → file completion only (`compgen -f`); the LLM is *not* called.
- **Double TAB** (`COMP_TYPE` 63) → asks the LLM, but only when file completion
  found no match for a non-empty word (an empty word is skipped — it would just
  list the whole directory).
- `~/.autocomplete/disabled` short-circuits the LLM call (`autocomplete disable`).

**Why the numbers were a bug, not decoration.** The multi-suggestion branch used
`awk '{print NR". "$0}'` to label entries, but the label was baked into
`COMPREPLY`, so accepting a suggestion inserted `1. ` *and* re-inserted the
command name (that branch did no prefix stripping). The single-suggestion branch
never had this. The fix collapsed both branches onto one `mapfile` line that
strips the typed command (`sed "s/${cmd}[[:space:]]*//"`) — no numbering, and
no colon escaping (see below). Don't reintroduce `NR. ` labels.

**Colon escaping was a bug — removed.** The hook used to run `sed 's/:/\\:/g'`
on each suggestion, but a pty test proved the backslash is inserted verbatim:
`COMPREPLY=("a\:b")` is accepted as `a\:b`, while `COMPREPLY=("a:b")` is
accepted cleanly as `a:b`. Colons are literal in `COMPREPLY`, so the escape just
baked a stray `\` into both the displayed list and the accepted entry. The
mapfile now strips the command name and leaves colons alone — don't reintroduce
the colon `sed`.

**Testing traps found the hard way:**
- The real hook loads from `~/.bashrc` (managed block), **not** from a `--rcfile`:
  `bash --norc --rcfile X` still sourced `~/.bashrc` here, so an `--rcfile` marker
  file never appeared even though the hook worked. Don't rely on `--rcfile` to
  isolate the hook; source it explicitly or test the installed `~/.bashrc`.
- Sending a prefix like `"ffmpeg \n"` to a pty **executes** it. To test completion
  you must send the prefix as raw text with **no trailing newline**, then TAB.
- The hook resolves `autocomplete` via `PATH` → `~/.local/bin/autocomplete`. After
  `cargo build`, copy the binary there (or run `pi-config-sync.py`) or you'll test
  a stale copy.

## Conventions

- Mirror autocomplete.sh behavior and flag names; this is a port, not a redesign.
- `config::VERSION` must stay in step with `Cargo.toml`'s `version`.
- Keep the release profile (`strip = true`) — the binary ships in an RPM.
- No secrets in code/tests; e2e.sh defaults to a throwaway local key and the
  test skips when no server is present.
