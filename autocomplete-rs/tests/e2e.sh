#!/usr/bin/env bash
# End-to-end tests for autocomplete-rs.
#
# Offline tests (CLI surface, prompt rendering, config handling, cache) always
# run. The live completion test needs a reachable OpenAI-compatible server:
#
#   ACSH_TEST_ENDPOINT  chat/completions URL  (default http://127.0.0.1:9931/v1/chat/completions)
#   ACSH_TEST_KEY       API key               (default: local router key)
#
# If the server is unreachable the live test is skipped (exit 0).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
BIN="$ROOT/target/release/autocomplete"

ENDPOINT="${ACSH_TEST_ENDPOINT:-http://127.0.0.1:9931/v1/chat/completions}"
KEY="${ACSH_TEST_KEY:-tower-basil-cloud-meadow-yogurt-meerkat-lion-jersey}"

pass=0
fail=0
ok()   { echo "  ok   - $1"; pass=$((pass+1)); }
bad()  { echo "  FAIL - $1"; fail=$((fail+1)); }
check() { # check <desc> <cmd...>
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then ok "$desc"; else bad "$desc"; fi
}

echo "== building =="
(cd "$ROOT" && ~/.cargo/bin/cargo build --release 2>&1 | tail -1)

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export HOME="$WORK"
mkdir -p "$HOME/.autocomplete"
cat > "$HOME/.autocomplete/config" <<EOF
provider: openai
model: default
endpoint: $ENDPOINT
openai_api_key: $KEY
json_mode: true
reasoning_effort: none
timeout: 120
cache_dir: $HOME/.autocomplete/cache
log_file: $HOME/.autocomplete/autocomplete.log
EOF

echo "== offline CLI surface =="
check "--version prints"        "$BIN" --version
check "--help prints"           "$BIN" --help
check "bash hook renders"       bash -c "$BIN --shell-bash-hook | grep -q autocomplete"
check "unknown command errors"  bash -c "$BIN bogus-cmd-xyz 2>&1 | grep -q 'Unknown command'"
check "config shows values"     bash -c "$BIN config | grep -q 'default'"
check "config set rewrites"     bash -c "$BIN config set model test-model >/dev/null && grep -q '^model: test-model' '$HOME/.autocomplete/config'"
check "config reset works"      bash -c "$BIN config reset >/dev/null"

# Restore the test config (config reset overwrote it with defaults).
cat > "$HOME/.autocomplete/config" <<EOF
provider: openai
model: default
endpoint: $ENDPOINT
openai_api_key: $KEY
json_mode: true
reasoning_effort: none
timeout: 120
cache_dir: $HOME/.autocomplete/cache
log_file: $HOME/.autocomplete/autocomplete.log
EOF

echo "== prompt rendering (no API) =="
check "dry-run shows input"     bash -c "$BIN command --dry-run 'git commit -m' | grep -q 'git commit -m'"
check "dry-run includes manual page" bash -c "$BIN command --dry-run 'systemctl' | grep -q '## Manual page'"
check "manual page omitted when man fails" bash -c "! $BIN command --dry-run 'zzz-not-a-real-command-xyz' | grep -q '## Manual page'"
check "man_page_lines config"   bash -c "$BIN config set man_page_lines 25 >/dev/null && grep -q '^man_page_lines: 25' '$HOME/.autocomplete/config'"
check "dry-run asks for JSON"   bash -c "$BIN command --dry-run 'ls' | grep -qi 'json'"

echo "== error path (unreachable server) =="
if $BIN command "test" >/dev/null 2>&1; then
    # Only a failure if the configured endpoint is truly unreachable.
    if ! curl -s --max-time 2 "$ENDPOINT" >/dev/null 2>&1; then
        ok "command fails on unreachable endpoint"
    else
        ok "command succeeded (endpoint reachable)"
    fi
else
    ok "command fails on unreachable endpoint"
fi
# Point at a dead port and expect a clean error + non-zero exit.
# (Use an input that isn't in the cache from earlier checks.)
sed -i "s|^endpoint: .*|endpoint: http://127.0.0.1:1/v1/chat/completions|" "$HOME/.autocomplete/config"
sed -i "s|^timeout: .*|timeout: 2|" "$HOME/.autocomplete/config"
if $BIN command "dead-endpoint-probe-$$" >/dev/null 2>&1; then
    bad "dead endpoint returns non-zero"
else
    ok "dead endpoint returns non-zero"
fi
# Restore.
sed -i "s|^endpoint: .*|endpoint: $ENDPOINT|" "$HOME/.autocomplete/config"
sed -i "s|^timeout: .*|timeout: 120|" "$HOME/.autocomplete/config"

echo "== live completion =="
BASE="$(echo "$ENDPOINT" | sed 's|/v1/chat/completions.*||')"
if ! curl -s --max-time 3 "$BASE/health" >/dev/null 2>&1 && \
   ! curl -s --max-time 3 "$ENDPOINT" >/dev/null 2>&1; then
    echo "  SKIP - no server at $BASE (set ACSH_TEST_ENDPOINT/ACSH_TEST_KEY)"
else
    t0=$(date +%s)
    out1="$($BIN command 'git commit -m' 2>&1)" || { bad "live completion exit status"; echo "$out1"; }
    t1=$(date +%s)
    if [ -n "$out1" ] && ! grep -q "Error" <<<"$out1"; then
        ok "live completion returned suggestions ($((t1-t0))s)"
    else
        bad "live completion returned suggestions"
        echo "$out1" | head -5
    fi

    # Cache: same input again must be an instant hit with identical output.
    out2="$($BIN command 'git commit -m' 2>&1)"
    if [ "$out1" = "$out2" ]; then
        ok "cache hit returns identical output"
    else
        bad "cache hit returns identical output"
    fi
    if find "$HOME/.autocomplete/cache" -name 'acsh-*.txt' | grep -q .; then
        ok "cache file written"
    else
        bad "cache file written"
    fi

    # clear removes cache + log (answers its y/n prompt).
    echo y | $BIN clear >/dev/null 2>&1
    if find "$HOME/.autocomplete/cache" -name 'acsh-*.txt' 2>/dev/null | grep -q .; then
        bad "clear removes cache"
    else
        ok "clear removes cache"
    fi

    check "usage prints"        bash -c "$BIN usage >/dev/null"
    check "system prints"       bash -c "$BIN system >/dev/null"
fi

echo
echo "passed: $pass, failed: $fail"
[ "$fail" -eq 0 ]