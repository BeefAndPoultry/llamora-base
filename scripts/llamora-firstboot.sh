#!/bin/bash
# llamora-firstboot.sh - one-time setup for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Guarded so it only runs once (see %post of the spec).
set -euo pipefail

BASE_DIR="/var/lib/llamora"
mkdir -p "${BASE_DIR}"

log() {
    echo "[llamora-firstboot] $*"
}

main() {
    log "Starting one-time Llamora setup"

    log "First-time setup complete"
}

main "$@"
