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

    # Detect free space using multiple methods since df --output=free -B1 may fail
    # inside the Anaconda %post chroot even when plain df -h works fine.
    # Try methods in order: classic df parsing, then stat filesystem free blocks.
    get_free_bytes() {
        local path="$1"
        local method=""
        local bytes=""

        # Method 1: Classic df parsing (works in chroot when --output=free doesn't)
        # Column 4 is "Available" in df output
        method="df -B1 ${path}"
        bytes=$(df -B1 "$path" 2>&1 | awk 'NR==2 {print $4}' | tr -d '[:space:]' || echo "")
        if [[ -n "$bytes" ]] && [[ "$bytes" =~ ^[0-9]+$ ]] && (( bytes > 0 )); then
            debug "Free space via ${method}: ${bytes}"
            echo "$bytes"
            return 0
        fi
        debug "Free space via ${method} failed: '${bytes}'"

        # Method 2: stat filesystem info (free blocks * fundamental block size)
        method="stat -f -c '%a*%S' ${path}"
        bytes=$(stat -f -c '%a*%S' "$path" 2>&1 || echo "")
        if [[ -n "$bytes" ]] && [[ "$bytes" =~ ^[0-9]+$ ]] && (( bytes > 0 )); then
            debug "Free space via ${method}: ${bytes}"
            echo "$bytes"
            return 0
        fi
        debug "Free space via ${method} failed: '${bytes}'"

        # Method 3: df with human-readable output and parse the 'Avail' column
        # (df -h worked in your debug output, so this should too)
        method="df -h ${path} (parse Avail column)"
        local avail_h
        avail_h=$(df -h "$path" 2>&1 | awk 'NR==2 {print $4}' | tr -d '[:space:]' || echo "")
        if [[ -n "$avail_h" ]]; then
            debug "df -h Avail column: ${avail_h}"
            # Convert human-readable to bytes (e.g., 75G -> 75161927680)
            local num unit mult=1
            if [[ "$avail_h" =~ ^([0-9]+)([KMGTPE]?)i?$ ]]; then
                num="${BASH_REMATCH[1]}"
                unit="${BASH_REMATCH[2]}"
                case "$unit" in
                    K) mult=$((1024)) ;;
                    M) mult=$((1024 * 1024)) ;;
                    G) mult=$((1024 * 1024 * 1024)) ;;
                    T) mult=$((1024 * 1024 * 1024 * 1024)) ;;
                    P) mult=$((1024 * 1024 * 1024 * 1024 * 1024)) ;;
                    *) mult=1 ;;
                esac
                bytes=$(( num * mult ))
                debug "Parsed ${avail_h} -> ${bytes} bytes"
                if (( bytes > 0 )); then
                    echo "$bytes"
                    return 0
                fi
            fi
        fi
        debug "Free space via ${method} failed: '${avail_h}'"

        # All methods failed
        debug "All free space detection methods failed for ${path}"
        echo "0"
        return 0
    }

    # Try /swap first, then / as fallback
    FREE_BYTES=$(get_free_bytes "$SWAP_DIR")
    if [[ "$FREE_BYTES" -eq 0 ]]; then
        debug "Trying / as fallback for free space detection"
        FREE_BYTES=$(get_free_bytes "/")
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
