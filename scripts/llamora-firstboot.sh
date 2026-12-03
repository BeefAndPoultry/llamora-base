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

main() {
    log "Starting one-time Llamora setup"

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

    # 5. Configure zswap (best-effort; skip on systems where it doesn't apply)
    if [ -x "${SCRIPT_DIR}/install-zswap.sh" ]; then
        "${SCRIPT_DIR}/install-zswap.sh" \
            && echo "Enabled zswap." \
            || echo "ZSWAP: setup skipped or failed; continuing." >&2
    fi

    log "First-time setup complete"
}

main "$@"
