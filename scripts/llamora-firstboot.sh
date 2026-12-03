#!/bin/bash
# llamora-firstboot.sh - one-time setup for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Guarded so it only runs once (see %post of the spec).
set -euo pipefail

BASE_DIR="/var/lib/llamora"
mkdir -p "${BASE_DIR}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() {
    echo "[llamora-firstboot] $*"
}

setup_snapper() {
    # 1. Configure Snapper for / (@root / root)
    if [ "$(findmnt -n -o FSTYPE /)" = "btrfs" ] && [ ! -f /etc/snapper/configs/root ]; then
        snapper --no-dbus -c root create-config /
        restorecon -Rv /.snapshots
    fi

    # 2. Configure Snapper for /home (@home / home)
    if [ "$(findmnt -n -o FSTYPE /home)" = "btrfs" ] && [ ! -f /etc/snapper/configs/home ]; then
        snapper --no-dbus -c home create-config /home
        snapper --no-dbus -c home set-config ALLOW_GROUPS=wheel
        restorecon -Rv /home/.snapshots
    fi

    # 3. Enable automatic timeline and cleanup timers (NO --now inside chroot!)
    if [ -f /etc/snapper/configs/root ] || [ -f /etc/snapper/configs/home ]; then
        systemctl enable snapper-timeline.timer snapper-cleanup.timer
    fi

    # 4. Take initial baseline snapshots
    if [ -f /etc/snapper/configs/root ]; then
        snapper --no-dbus -c root create -d "Initial Llamora snapshot"
    fi

    if [ -f /etc/snapper/configs/home ]; then
        snapper --no-dbus -c home create -d "Initial Llamora home snapshot"
    fi

    systemctl enable --now grub-btrfsd.service

    # Take an initial snapper snapshot of the root subvolume so the freshly-configured
    # system can be rolled back. Skip silently when the root filesystem is not Btrfs
    # or snapper is unavailable: first boot must succeed regardless, and snapshotted
    # restore is a best-effort convenience (issue: system rollback).
    if command -v snapper >/dev/null 2>&1 && [ "$(stat -fc %T /)" == "btrfs" ]; then
        snapper -c root create -d "Initial Llamora snapshot" \
            && echo "Created initial snapper snapshot of /." \
            || echo "SNAPSHOT: snapper snapshot creation failed; continuing without it." >&2
    fi
}

llama() {
    # --- llama.cpp inference server --------------------------------------
    # Generate the API key *before* starting llama-server so the first launch
    # already requires it (the launcher reads /etc/llama-cpp/apikey). The server
    # only listens on 127.0.0.1 (loopback), so writing the key world-readable here
    # is safe; users read it to configure OpenAI-compatible clients (pi-agent, ...).
    # Skip generation if generate_key.py is absent so first boot still works.
    if [ -s /etc/llama-cpp/apikey ]; then
        echo "LLM API key already present at /etc/llama-cpp/apikey; reusing it."
    else
        if [ -x "${SCRIPT_DIR}/generate_key.py" ]; then
            mkdir -p /etc/llama-cpp
            if python3 "${SCRIPT_DIR}/generate_key.py" > /etc/llama-cpp/apikey; then
                chmod 0644 /etc/llama-cpp/apikey
                echo "Wrote LLM API key to /etc/llama-cpp/apikey (world-readable; loopback-only server)."
            else
                echo "generate_key.py failed; skipping API key generation." >&2
            fi
        else
            echo "generate_key.py not found or not executable; skipping API key generation." >&2
        fi
    fi

    # Enable the llama.cpp inference server. Best-effort so first boot succeeds
    # even if --now can't start it (e.g. inside the %root or when llama-cpp isn't
    # installed yet); enablement persists and the service starts on the live
    # system. Mirrors agentic-firstboot.sh.
    if rpm -q llama-cpp >/dev/null 2>&1; then
        systemctl enable --now llama-server.service \
            && echo "Enabled llama-server.service." \
            || echo "LLAMA-SERVER: enable/start failed; continuing." >&2
    else
        echo "llama-cpp is not installed; skipping llama-server."
    fi

    # Reconcile each existing user's pi agent config from the live local LLM stack
    # (API key, host/port, model preset). Defensive: exits 0 on any problem.
    if [ -x "${SCRIPT_DIR}/pi-config-sync.py" ]; then
        "${SCRIPT_DIR}/pi-config-sync.py" \
            && echo "Synced pi agent config from llama-server." \
            || echo "PI-CONFIG-SYNC: failed; continuing." >&2
    else
        echo "pi-config-sync.py missing; skipping pi agent config sync." >&2
    fi
}

create_user_desktop_shortcuts() {
    # Place the same shortcuts on each existing user's ~/Desktop. First boot
    # runs as root, so the freshly written .desktop files are root-owned; chown
    # them to the user. Best-effort per user: skip anyone whose Desktop we can't
    # populate or hand off so a single bad user never fails first boot.
    for home in /home/*/; do
        [ -d "${home}" ] || continue
        user="$(basename "${home}")"
        dest="${home}Desktop"
        if "${SCRIPT_DIR}/create-shortcuts.sh" "${dest}"; then
            # Files were written by root (inside this dir); hand ownership of the
            # dir and everything inside it to the user (owner only, preserving any
            # existing group).
            if chown -R "${user}" "${dest}" 2>/dev/null; then
                echo "Created desktop shortcuts for ${user}."
            else
                echo "CREATE-SHORTCUTS: chown failed for ${user}; files may be root-owned." >&2
            fi
        else
            echo "CREATE-SHORTCUTS: failed for ${user}; skipping." >&2
        fi
    done
}

create_shortcuts() {
    # Create the Llamora agentic desktop shortcuts for all users. The four
    # .desktop files only make sense once the API key, server URL and agent that
    # this machine generated exist, so we build them at first boot rather than
    # shipping them in the image overlay. Best-effort: a failure here must not
    # fail first boot. Mirrors the original agentic layer behaviour.
    if [ -x "${SCRIPT_DIR}/create-shortcuts.sh" ]; then
        "${SCRIPT_DIR}/create-shortcuts.sh" /usr/share/applications \
            && echo "Created system-wide application shortcuts." \
            || echo "CREATE-SHORTCUTS: failed; continuing." >&2

        # Per-user shortcuts on each existing user's ~/Desktop.
        create_user_desktop_shortcuts

    else
        echo "create-shortcuts.sh missing; skipping desktop shortcuts." >&2
    fi
}

main() {
    log "Starting one-time Llamora setup"

    setup_snapper

    # Configure zswap (best-effort; skip on systems where it doesn't apply)
    if [ -x "${SCRIPT_DIR}/install-zswap.sh" ]; then
        "${SCRIPT_DIR}/install-zswap.sh" \
            && echo "Enabled zswap." \
            || echo "ZSWAP: setup skipped or failed; continuing." >&2
    fi

    llama

    create_shortcuts

    log "First-time setup complete"
}

main "$@"
