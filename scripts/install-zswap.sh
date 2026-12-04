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
if [[ "$(stat -f -c %T /)" == "btrfs" ]]; then
    if [[ ! -d /swap ]]; then
        btrfs subvolume create /swap
    fi

    if [[ "$IN_CHROOT" -eq 0 ]]; then
        swapoff /swap/swapfile 2>/dev/null || true
    fi
    rm -f /swap/swapfile

    SWAP_MAX_MB=$(( 20 * 1024 )) # 20,480 MB (20 GiB)
    SWAP_MIN_MB=1024             # don't create a swapfile smaller than 1 GiB
    FREE_BYTES=$(df --output=free -B1 -- /swap 2>/dev/null | tail -n1 | tr -d '[:space:]' || echo 0)
    [[ -z "$FREE_BYTES" ]] && FREE_BYTES=0

    DESIRED_MB=$(( FREE_BYTES / 1024 / 1024 / 4 ))
    if (( DESIRED_MB > SWAP_MAX_MB )); then
        DESIRED_MB=$SWAP_MAX_MB
    fi
    if (( DESIRED_MB < SWAP_MIN_MB )); then
        DESIRED_MB=$SWAP_MIN_MB
    fi
    # Never demand more than what's actually free (mkswapfile would fail)
    FREE_MB=$(( FREE_BYTES / 1024 / 1024 ))
    if (( DESIRED_MB > FREE_MB )); then
        DESIRED_MB=$FREE_MB
    fi

    SWAP_SIZE="${DESIRED_MB}m"
    echo "Creating Btrfs swapfile of ${SWAP_SIZE} (free space: ${FREE_MB} MB)..."
    btrfs filesystem mkswapfile --size "$SWAP_SIZE" --uuid clear /swap/swapfile

    if ! grep -q '^/swap/swapfile[[:space:]]' /etc/fstab; then
        echo "/swap/swapfile none swap defaults 0 0" >> /etc/fstab
    fi

    # Only swapon when NOT inside Anaconda %post chroot
    if [[ "$IN_CHROOT" -eq 0 ]]; then
        swapon /swap/swapfile
    fi
fi
