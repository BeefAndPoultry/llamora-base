#!/bin/bash
# llamora-firstinstall.sh - one-time setup for Llamora
# Installed to /usr/libexec/llamora/ by llamora-base
# Called by llamora-postinstall.sh on first install only. This script performs
# the initial system setup that should only run once. Subsequent package
# updates are handled by llamora-update.sh via llamora-postinstall.sh.
set -euo pipefail

BASE_DIR="/var/lib/llamora"
mkdir -p "${BASE_DIR}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() {
    echo "[llamora-firstinstall] $*"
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

    systemctl enable --now grub-btrfsd.service
}

setup_btrfs_quotas() {
    # Enable Btrfs quotas (qgroups) on the root filesystem so per-subvolume
    # space is tracked and snapshot send/receive works. Quotas are a
    # per-filesystem property: one enable + one recursive rescan on / covers
    # every subvolume of that filesystem (Llamora's @ and @home live on the
    # same device). Deliberately NOT done for other btrfs devices. Best-effort:
    # never fail first boot.
    if [ "$(findmnt -n -o FSTYPE /)" != "btrfs" ]; then
        log "QUOTAS: / is not btrfs; skipping."
        return
    fi
    if btrfs quota enable /; then
        log "Enabled btrfs quotas on /."
    else
        log "QUOTAS: enable on / failed; continuing." >&2
        return
    fi
    # The rescan walks the whole subvolume tree once so pre-existing
    # subvolumes (e.g. snapper snapshots) get qgroups; it can take a while on
    # large filesystems, so failures here are non-fatal.
    if btrfs quota rescan /; then
        log "Quota rescan of / complete."
    else
        log "QUOTAS: rescan of / failed; accounting may be incomplete." >&2
    fi
}

create_user_desktop_shortcuts() {
    # Place the same shortcuts on each existing user's ~/Desktop. First boot
    # runs as root, so the freshly written .desktop files are root-owned; chown
    # them to the user. Best-effort per user: skip anyone whose Desktop we can't
    # populate or hand off so a single bad user never fails first boot.

    # Add shortcuts to the skeleton Desktop directory for future users.
    # This ensures new accounts created after the first install will have
    # the desktop shortcuts automatically copied from /etc/skel.
    local skel_dest="/etc/skel/Desktop"
    if bash "${SCRIPT_DIR}/create-shortcuts.sh" "${skel_dest}"; then
        echo "Created desktop shortcuts in ${skel_dest} for future users."
    else
        echo "CREATE-SHORTCUTS: failed for skeleton directory; skipping." >&2
    fi

    for home in /home/*/; do
        [ -d "${home}" ] || continue
        user="$(basename "${home}")"
        dest="${home}Desktop"
        if bash "${SCRIPT_DIR}/create-shortcuts.sh" "${dest}"; then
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
    # fail first boot.
    if [ -f "${SCRIPT_DIR}/create-shortcuts.sh" ]; then
        bash "${SCRIPT_DIR}/create-shortcuts.sh" /usr/share/applications \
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

    # Enable btrfs quotas so snapshot space accounting and send/receive work
    setup_btrfs_quotas

    # Configure zswap (best-effort; skip on systems where it doesn't apply)
    if [ -f "${SCRIPT_DIR}/install-zswap.sh" ]; then
        bash "${SCRIPT_DIR}/install-zswap.sh" \
            && echo "Enabled zswap." \
            || echo "ZSWAP: setup skipped or failed; continuing." >&2
    fi

    create_shortcuts

    log "First-time setup complete"
}

main "$@"