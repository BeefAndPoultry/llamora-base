#!/bin/bash
# llamora-update.sh - per-release update hook for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Placeholder for future update-specific logic.
#
# Note: Most update tasks (llama-server restart, pi-config-sync) are now handled
# by llamora-postinstall.sh which runs on every install/update. This script is
# kept as a placeholder for any future update-specific operations that may be
# needed in the future.
set -euo pipefail

log() {
    echo "[llamora-update] $*"
}

log "Update hook executed (no-op; see llamora-postinstall.sh for update logic)"

exit 0
