#!/usr/bin/env bash
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Error: Please run this script as root." >&2
    exit 1
fi

COMPRESSOR="zstd"
MAX_POOL_PERCENT="25"
ZSWAP_PARAMS="zswap.enabled=1 zswap.compressor=${COMPRESSOR} zswap.max_pool_percent=${MAX_POOL_PERCENT}"

# Detect whether we are inside an Anaconda/container chroot
IN_CHROOT=0
if ! cmp -s /proc/1/mountinfo /proc/self/mountinfo 2>/dev/null; then
    IN_CHROOT=1
fi

# Debug helper: emit a snapshot of the mount/free-space view we are working with.
# Best-effort only: this script runs inside the Anaconda %post chroot, where some
# tools may be absent, and a diagnostic failure must never abort the setup.
debug() {
    echo "[install-zswap] $*"
}

dump_mount_debug() {
    debug "Debug snapshot: mounts and free space"
    if command -v findmnt >/dev/null 2>&1; then
        debug "--- findmnt ---"
        findmnt 2>&1 | sed 's/^/[install-zswap]   /' || true
    else
        debug "findmnt not available; falling back to /proc/self/mounts"
        cat /proc/self/mounts 2>/dev/null | sed 's/^/[install-zswap]   /' || true
    fi
    debug "--- df -h ---"
    df -h 2>&1 | sed 's/^/[install-zswap]   /' || true
}

# 1. Disable zram-generator so zram doesn't compete with zswap
mkdir -p /etc/systemd
: > /etc/systemd/zram-generator.conf
if [[ "$IN_CHROOT" -eq 0 ]]; then
    swapoff /dev/zram0 2>/dev/null || true
    zramctl -r /dev/zram0 2>/dev/null || true
fi

# 2. Apply zswap at runtime ONLY if running on a live booted system (not in %post chroot)
if [[ "$IN_CHROOT" -eq 0 && -d /sys/module/zswap/parameters ]]; then
    echo "Applying zswap settings to running kernel..."
    echo "$COMPRESSOR" > /sys/module/zswap/parameters/compressor || true
    echo "$MAX_POOL_PERCENT" > /sys/module/zswap/parameters/max_pool_percent || true
    echo 1 > /sys/module/zswap/parameters/enabled || true
fi

# 3. Persist zswap kernel parameters across reboots (Fedora GRUB + BLS)
GRUB_FILE="/etc/default/grub"
if [[ -f "$GRUB_FILE" ]]; then
    cp "$GRUB_FILE" "${GRUB_FILE}.bak"
    sed -i -E 's/[[:space:]]*zswap\.[a-z_]+=[a-zA-Z0-9_]+//g' "$GRUB_FILE"

    if grep -q '^GRUB_CMDLINE_LINUX=' "$GRUB_FILE"; then
        sed -i -E "s|^(GRUB_CMDLINE_LINUX=\"[^\"]*)\"|\1 ${ZSWAP_PARAMS}\"|" "$GRUB_FILE"
    else
        echo "GRUB_CMDLINE_LINUX=\"${ZSWAP_PARAMS}\"" >> "$GRUB_FILE"
    fi
fi

if [[ -f /etc/kernel/cmdline ]]; then
    sed -i -E 's/[[:space:]]*zswap\.[a-z_]+=[a-zA-Z0-9_]+//g' /etc/kernel/cmdline
    sed -i -E "s|$| ${ZSWAP_PARAMS}|" /etc/kernel/cmdline
fi

if command -v grubby >/dev/null 2>&1; then
    grubby --update-kernel=ALL --remove-args="zswap.enabled zswap.compressor zswap.max_pool_percent" || true
    grubby --update-kernel=ALL --args="${ZSWAP_PARAMS}" || true
fi

if [[ -d /boot/grub2 ]]; then
    grub2-mkconfig -o /boot/grub2/grub.cfg || true
fi

# 4. Create Btrfs swapfile on /swap (target = min(free_space / 4, 20 GB))
debug "Running in chroot: ${IN_CHROOT} (1 = Anaconda/container chroot)"
if [[ "$(stat -f -c %T /)" == "btrfs" ]]; then
    SWAP_DIR=/swap
    debug "Root filesystem is btrfs; ensuring swap subvolume at ${SWAP_DIR}"
    if [[ ! -d "$SWAP_DIR" ]]; then
        debug "Creating btrfs subvolume ${SWAP_DIR}"
        btrfs subvolume create "$SWAP_DIR"
    fi

    if [[ "$IN_CHROOT" -eq 0 ]]; then
        swapoff "$SWAP_DIR/swapfile" 2>/dev/null || true
    fi
    rm -f "$SWAP_DIR/swapfile" || true

    # Capture the mount/free-space view before sizing the swapfile so failures
    # like the "swapfile needs to be at least 40 KiB" error can be diagnosed.
    dump_mount_debug

    SWAP_MAX_MB=$(( 20 * 1024 )) # 20,480 MB (20 GiB)
    SWAP_MIN_MB=1024             # don't create a swapfile smaller than 1 GiB

    # A newly created Btrfs subvolume may still be invisible to df while the
    # installer chroot's mount/quota views settle. Fall back to the filesystem
    # containing /swap so first install does not try to create a 0-byte file.
    FREE_BYTES=$(df --output=free -B1 -- "$SWAP_DIR" 2>/dev/null | tail -n1 | tr -d '[:space:]' || echo 0)
    debug "df --output=free -B1 ${SWAP_DIR} -> '${FREE_BYTES}'"
    if [[ -z "$FREE_BYTES" ]] || (( FREE_BYTES <= 0 )); then
        FREE_BYTES=$(df --output=free -B1 -- / 2>/dev/null | tail -n1 | tr -d '[:space:]' || echo 0)
        debug "df --output=free -B1 / fallback -> '${FREE_BYTES}'"
    fi
    [[ -z "$FREE_BYTES" ]] && FREE_BYTES=0

    DESIRED_MB=$(( FREE_BYTES / 1024 / 1024 / 4 ))
    if (( DESIRED_MB > SWAP_MAX_MB )); then
        DESIRED_MB=$SWAP_MAX_MB
    fi
    if (( DESIRED_MB < SWAP_MIN_MB )); then
        DESIRED_MB=$SWAP_MIN_MB
    fi

    # Never demand more than what is actually free (mkswapfile would fail).
    FREE_MB=$(( FREE_BYTES / 1024 / 1024 ))
    if (( DESIRED_MB > FREE_MB )); then
        DESIRED_MB=$FREE_MB
    fi

    debug "Swap sizing: free=${FREE_MB} MB, desired=${DESIRED_MB} MB, min=${SWAP_MIN_MB} MB, max=${SWAP_MAX_MB} MB"
    if (( DESIRED_MB < SWAP_MIN_MB && FREE_MB < SWAP_MIN_MB )); then
        echo "Not enough free space for a ${SWAP_MIN_MB} MiB swapfile (free: ${FREE_MB} MB); skipping swapfile." >&2
    else
        SWAP_SIZE="${DESIRED_MB}m"
        echo "Creating Btrfs swapfile of ${SWAP_SIZE} (free space: ${FREE_MB} MB)..."
        debug "Running: btrfs filesystem mkswapfile --size ${SWAP_SIZE} --uuid clear ${SWAP_DIR}/swapfile"
        btrfs filesystem mkswapfile --size "$SWAP_SIZE" --uuid clear "$SWAP_DIR/swapfile"

        if ! grep -q '^/swap/swapfile[[:space:]]' /etc/fstab; then
            echo "/swap/swapfile none swap defaults 0 0" >> /etc/fstab
        fi

        # Only swapon when NOT inside Anaconda %post chroot
        if [[ "$IN_CHROOT" -eq 0 ]]; then
            swapon "$SWAP_DIR/swapfile"
        fi
    fi
fi
