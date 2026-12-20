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
#   - Rebranding the release files so the OS identifies as Llamora [before dispatch]
#   - Running pi-config-sync to reconcile user configs with the live stack [after dispatch]
#     (must run after firstinstall/update so models.ini is up-to-date)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INIT_MARKER="/var/lib/llamora/.initialized"
BASE_DIR="/var/lib/llamora"

# Get the current package version for version tracking
get_current_version() {
    # During an RPM transaction the new package may not be visible to rpm -q yet.
    # RPM exposes the transaction version in $VERSION; fall back to the package
    # database when the script is run manually outside a transaction.
    if [ -n "${VERSION:-}" ]; then
        printf '%s\n' "${VERSION}-${RELEASE:-1}"
    else
        rpm -q --qf '%{VERSION}-%{RELEASE}' llamora-base 2>/dev/null || echo "unknown"
    fi
}

# Read the version from the init marker file, or return empty if not set
read_init_version() {
    if [ -f "${INIT_MARKER}" ]; then
        cat "${INIT_MARKER}" 2>/dev/null || echo ""
    else
        echo ""
    fi
}

log() {
    echo "[llamora-postinstall] $*"
}

log "Starting llamora-postinstall.sh from ${SCRIPT_DIR}"
# Ensure /var/lib/llamora exists
mkdir -p "${BASE_DIR}"

# --- Common tasks: run on every install/update ---

# Generate the API key if it doesn't exist yet. This ensures the key is always
# available regardless of whether this is a first install or an update.
#
# The key script is invoked with an explicit "python3" rather than relying on its
# executable bit: the RPM %install step installs *.py as 0755, but during an
# Anaconda install the %post runs inside the installer chroot where the file mode
# observed can differ, and a missing +x silently skipped key generation. Passing
# the interpreter explicitly makes the call independent of the mode bit; we only
# need the file to exist.
ensure_api_key() {
    local key_script="${SCRIPT_DIR}/generate_key.py"

    if [ -s /etc/llama-cpp/apikey ]; then
        log "API key already present at /etc/llama-cpp/apikey."
        return 0
    fi

    if [ ! -f "${key_script}" ]; then
        log "generate_key.py not found at ${key_script}; skipping API key generation." >&2
        return 0
    fi

    mkdir -p /etc/llama-cpp
    if python3 "${key_script}" > /etc/llama-cpp/apikey; then
        chmod 0644 /etc/llama-cpp/apikey
        log "Generated new API key at /etc/llama-cpp/apikey."
    else
        log "generate_key.py failed; skipping API key generation." >&2
        # Don't leave a truncated/empty key file behind on failure.
        rm -f /etc/llama-cpp/apikey
    fi
}

# Rebrand the Fedora release files so the OS identifies as Llamora. Llamora is
# a Fedora remix and keeps the fedora-release-* packages (their files own the
# branding), so we rewrite the files they install on every install/update.
# Idempotent: skipped once /usr/lib/os-release already has ID=llamora. Note
# /usr/lib/os-release is owned by fedora-release-common, so a future update of
# that package restores the Fedora file until the next llamora-base update.
apply_release_branding() {
    local os_release=/usr/lib/os-release
    if [[ ! -f $os_release ]] || grep -q '^ID=llamora$' "$os_release"; then
        return 0
    fi

    cat > "$os_release" <<'EOF'
NAME="Llamora Linux"
VERSION="45 (KDE Plasma Desktop Edition)"
RELEASE_TYPE=stable
ID=llamora
ID_LIKE=fedora
VERSION_ID=45
VERSION_CODENAME=""
PRETTY_NAME="Llamora Linux 45 (KDE Plasma Desktop Edition)"
ANSI_COLOR="0;38;2;60;110;180"
LOGO=llamora-logo-icon
CPE_NAME="cpe:/o:llamora:llamora:45"
DEFAULT_HOSTNAME="llamora"
HOME_URL="https://github.com/BeefAndPoultry/llamora"
DOCUMENTATION_URL="https://github.com/BeefAndPoultry/llamora#readme"
SUPPORT_URL="https://github.com/BeefAndPoultry/llamora/issues"
BUG_REPORT_URL="https://github.com/BeefAndPoultry/llamora/issues"
REDHAT_BUGZILLA_PRODUCT="Llamora"
REDHAT_BUGZILLA_PRODUCT_VERSION=45
REDHAT_SUPPORT_PRODUCT="Llamora"
REDHAT_SUPPORT_PRODUCT_VERSION=45
VARIANT="KDE Plasma Desktop Edition"
VARIANT_ID=kde
EOF

    # /etc/fedora-release and /etc/system-release are symlinks to these; the
    # former feeds GRUB_DISTRIBUTOR (kernel menu titles) via /etc/system-release.
    echo "Llamora Linux release 45" > /usr/lib/fedora-release
    echo "cpe:/o:llamora:llamora:45" > /usr/lib/system-release-cpe

    log "Release files rebranded to Llamora Linux"
}

# Seed the live models-override.conf from the packaged default
# (models-override.default.conf) only when the live file is missing. The RPM
# ships the template under a .default name so it can always be overwritten on
# upgrade, but never overwrites a user's existing live config.
seed_models_override() {
    local default_conf="/etc/llamora/models-override.default.conf"
    local live_conf="/etc/llamora/models-override.conf"

    mkdir -p /etc/llamora

    if [ -f "${live_conf}" ]; then
        log "models-override.conf already present; leaving it untouched."
        return 0
    fi

    if [ -f "${default_conf}" ]; then
        if cp -f "${default_conf}" "${live_conf}"; then
            chmod 0644 "${live_conf}"
            log "Seeded models-override.conf from the packaged default."
        else
            log "Could not seed models-override.conf from default; continuing." >&2
        fi
    else
        log "models-override.default.conf not present; skipping live seeding." >&2
    fi
}

# Enable and restart the llama.cpp inference server. Idempotent:
# - If the llama-cpp package is installed, always enable the unit (so a
#   previously masked/disabled unit gets re-enabled), then daemon-reload and
#   restart it. --now is not needed because restart both starts the unit now
#   and keeps the enable state applied.
# Best-effort so post-install succeeds even if the service is absent.
enable_llama_server() {
    if rpm -q llama-cpp >/dev/null 2>&1; then
        systemctl enable llama-server.service \
            && log "Enabled llama-server.service." \
            || log "LLAMA-SERVER: enable failed; continuing." >&2
        systemctl daemon-reload
        if systemctl restart llama-server.service; then
            log "Reloaded systemd and restarted llama-server.service."
        else
            log "llama-server.service restart failed; continuing." >&2
        fi
    else
        log "llama-cpp is not installed; skipping llama-server."
    fi
}

# Reconcile each existing user's pi agent config from the live local LLM stack
# (API key, host/port, model preset). Best-effort: exits 0 on any problem.
sync_pi_configs() {
    if [ -f "${SCRIPT_DIR}/pi-config-sync.py" ]; then
        if python3 "${SCRIPT_DIR}/pi-config-sync.py"; then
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

    # Common task: rebrand the release files so the OS identifies as Llamora
    apply_release_branding

    # Common task: seed models-override.conf from the packaged default (only if
    # missing) so a user's existing file is preserved across upgrades. Runs
    # before llama-server is enabled so the override is live on first install.
    seed_models_override

    # Get current version and check if this is first install or update
    current_version="$(get_current_version)"
    stored_version="$(read_init_version)"
    
    # Dispatch to first-install or update hook
    if [ ! -f "${INIT_MARKER}" ]; then
        log "First install detected; running first-install setup."
        if bash "${SCRIPT_DIR}/llamora-firstinstall.sh"; then
            # Write the current version to the marker file
            if ! echo "${current_version}" > "${INIT_MARKER}"; then
                log "ERROR: could not write the initialization marker ${INIT_MARKER}" >&2
                exit 1
            fi
            log "Initialization marker written successfully with version: ${current_version}"
        else
            status=$?
            log "ERROR: first-install setup failed with status ${status}; it will be retried on a later package install." >&2
            exit "$status"
        fi
    else
        log "System already initialized (stored version: ${stored_version}); running update hook."
        if ! bash "${SCRIPT_DIR}/llamora-update.sh"; then
            status=$?
            log "ERROR: update hook failed with status ${status}" >&2
            exit "$status"
        fi
        # Update the version marker after successful update
        if [ "${current_version}" != "${stored_version}" ]; then
            if ! echo "${current_version}" > "${INIT_MARKER}"; then
                log "ERROR: could not update the initialization marker ${INIT_MARKER}" >&2
                exit 1
            fi
            log "Initialization marker updated to version: ${current_version}"
        fi
    fi

    # Common task: ensure llama-server is enabled (or restarted if already enabled)
    enable_llama_server

    # Common task: sync pi configs (must run after dispatch so models.ini is
    # up-to-date). pi-config-sync.py also copies the packaged APPEND_SYSTEM.md
    # and skills from /etc/skel/.pi/agent/ into every user's ~/.pi/agent/.
    sync_pi_configs

    # Common task: install and configure the KDE-AI-Chat widget
    python3 "${SCRIPT_DIR}/kde-aichat-install.py" || log "KDE-AI-Chat widget setup skipped; continuing." >&2

    log "Post-install/update processing complete"
}

main "$@"