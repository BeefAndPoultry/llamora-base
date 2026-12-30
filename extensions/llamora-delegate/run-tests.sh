#!/usr/bin/env bash
# run-tests.sh — syncs the extension sources into the probe scaffold and runs
# the definition-surface tests (test-definitions.ts).
#
# The repo itself has no node_modules (pi provides the runtime deps when the
# extension loads), so the tests run inside a scaffold that carries the
# packages the test chain VALUE-imports:
#   @sinclair/typebox               — definition.ts
#   @earendil-works/pi-coding-agent — config.ts (getAgentDir)
#   @earendil-works/pi-tui          — overlay.ts (via runner.ts)
# (test-definitions.ts → definition.ts → core.ts → config.ts / runner.ts →
#  overlay.ts pulls in all three; type-only imports are stripped by node.)
# The scaffold is recreated with these deps if any are missing.
#
# Usage: ./run-tests.sh   (exit 0 = all pass, 1 = at least one failure)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCAFFOLD="${SCAFFOLD:-/tmp/dtest}"

mkdir -p "$SCAFFOLD"
if [ ! -d "$SCAFFOLD/node_modules/@sinclair/typebox" ] \
	|| [ ! -d "$SCAFFOLD/node_modules/@earendil-works/pi-coding-agent" ] \
	|| [ ! -d "$SCAFFOLD/node_modules/@earendil-works/pi-tui" ]; then
	echo "scaffold missing deps — installing into $SCAFFOLD ..."
	cd "$SCAFFOLD"
	[ -f package.json ] || npm init -y >/dev/null
	npm install --no-audit --no-fund @sinclair/typebox @earendil-works/pi-coding-agent @earendil-works/pi-tui >/dev/null
fi

cp "$REPO"/*.ts "$SCAFFOLD"/
cd "$SCAFFOLD"
exec node test-definitions.ts "$@"
