#!/bin/bash
# llamora-update.sh - per-release update hook for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Runs on every package install/upgrade once initial firstboot has completed
# (see the %post else-branch of the spec). Its job after first boot is to keep
# the running stack in sync with the newly installed package: restart the
# inference server so it picks up any changed config, and re-sync each user's
# pi agent config from the live stack.
set -euo pipefail

BASE_DIR="/var/lib/llamora"
mkdir -p "${BASE_DIR}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() {
    echo "[llamora-update] $*"
}

# Restart the llama.cpp inference server so it reloads changed config.
# Best-effort: skip silently when the package/service is absent so an update
# on a minimal install still succeeds.
if systemctl status llama-server.service >/dev/null 2>&1; then
    if systemctl restart llama-server.service; then
        log "Restarted llama-server.service."
    else
        log "llama-server.service restart failed; continuing." >&2
    fi
else
    log "llama-server.service not present; skipping restart."
fi

# Reconcile each existing user's pi agent config from the live local LLM stack
# (API key, host/port, model preset). Best-effort: a failure here must not fail
# the package update. Mirrors the pi-config-sync step in llamora-firstboot.sh.
if [ -x "${SCRIPT_DIR}/pi-config-sync.py" ]; then
    if "${SCRIPT_DIR}/pi-config-sync.py"; then
        log "Synced pi agent config from llama-server."
    else
        log "pi-config-sync.py failed; continuing." >&2
    fi
else
    log "pi-config-sync.py missing; skipping pi agent config sync."
fi

exit 0
