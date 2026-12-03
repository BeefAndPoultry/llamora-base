#!/bin/bash
# llamora-update.sh - per-release update hook for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Runs on every package install/upgrade once initial firstboot has completed.
#
# This is currently a placeholder: it acknowledges the new release and leaves
# the exit status 0 so package operations succeed. Implement update logic here
# (migrate configs, re-run targeted setup steps, bump the .initialized marker,
# etc.) before shipping anything beyond a no-op.
set -euo pipefail

BASE_DIR="/var/lib/llamora"
mkdir -p "${BASE_DIR}"

log() {
    echo "[llamora-update] $*"
}

log "llamora-base upgrade detected; no update steps implemented yet (placeholder)."
exit 0
