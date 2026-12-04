#!/bin/bash
# llamora-postinstall.sh - post-install/update orchestrator for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Runs on every package install/upgrade via the RPM %post. This is the main
# entry point; it decides whether this is a first install or a subsequent update
# and dispatches to the appropriate script:
#   - First install: runs llamora-firstinstall.sh (one-time setup), then marks
#     the system as initialized.
#   - Subsequent installs: runs llamora-update.sh (restart server, re-sync pi).
#
# This script also handles tasks that should run on **every** install/update:
#   - Ensuring the API key exists (generates it if missing) [before dispatch]
#   - Running pi-config-sync to reconcile user configs with the live stack [after dispatch]
#     (must run after firstinstall/update so models.ini is up-to-date)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INIT_MARKER="/var/lib/llamora/.initialized"
BASE_DIR="/var/lib/llamora"

log() {
    echo "[llamora-postinstall] $*"
}

# Ensure /var/lib/llamora exists
mkdir -p "${BASE_DIR}"

# --- Common tasks: run on every install/update ---

# Generate the API key if it doesn't exist yet. This ensures the key is always
# available regardless of whether this is a first install or an update.
ensure_api_key() {
    if [ -s /etc/llama-cpp/apikey ]; then
        log "API key already present at /etc/llama-cpp/apikey."
    else
        if [ -x "${SCRIPT_DIR}/generate_key.py" ]; then
            mkdir -p /etc/llama-cpp
            if python3 "${SCRIPT_DIR}/generate_key.py" > /etc/llama-cpp/apikey; then
                chmod 0644 /etc/llama-cpp/apikey
                log "Generated new API key at /etc/llama-cpp/apikey."
            else
                log "generate_key.py failed; skipping API key generation." >&2
            fi
        else
            log "generate_key.py not found or not executable; skipping API key generation." >&2
        fi
    fi
}

# Reconcile each existing user's pi agent config from the live local LLM stack
# (API key, host/port, model preset). Best-effort: exits 0 on any problem.
sync_pi_configs() {
    if [ -x "${SCRIPT_DIR}/pi-config-sync.py" ]; then
        if "${SCRIPT_DIR}/pi-config-sync.py"; then
            log "Synced pi agent config from llama-server."
        else
            log "pi-config-sync.py failed; continuing." >&2
        fi
    else
        log "pi-config-sync.py missing; skipping pi agent config sync." >&2
    fi
}

# --- Main logic ---

main() {
    log "Starting post-install/update processing"

    # Common task: ensure API key exists (run first so it's available)
    ensure_api_key

    # Dispatch to first-install or update hook
    if [ ! -f "${INIT_MARKER}" ]; then
        log "First install detected; running first-install setup."
        if "${SCRIPT_DIR}/llamora-firstinstall.sh"; then
            if ! touch "${INIT_MARKER}"; then
                log "ERROR: could not write the initialization marker ${INIT_MARKER}" >&2
                exit 1
            fi
            log "Initialization marker written successfully."
        else
            status=$?
            log "ERROR: first-install setup failed with status ${status}; it will be retried on a later package install." >&2
            exit "$status"
        fi
    else
        log "System already initialized; running update hook."
        if ! "${SCRIPT_DIR}/llamora-update.sh"; then
            status=$?
            log "ERROR: update hook failed with status ${status}" >&2
            exit "$status"
        fi
    fi

    # Common task: sync pi configs (must run after dispatch so models.ini is up-to-date)
    sync_pi_configs

    log "Post-install/update processing complete"
}

main "$@"