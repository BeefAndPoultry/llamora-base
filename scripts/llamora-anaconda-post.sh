#!/bin/bash
# llamora-anaconda-post.sh - Post-upgrade hook for Llamora
# This script runs after the main dnf upgrade in the Anaconda post-script,
# outside of the dnf lock. It auto-detects NVIDIA GPUs and installs the
# appropriate driver branch.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() {
    echo "[llamora-anaconda-post] $*"
}

log "Starting post-upgrade tasks..."

bash "${SCRIPT_DIR}/install-nvidia-drivers.sh"

# Add other post-upgrade tasks here as needed

log "Post-upgrade tasks completed."

exit 0
