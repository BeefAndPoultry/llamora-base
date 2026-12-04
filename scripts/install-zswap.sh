#!/usr/bin/env bash
set -euo pipefail

# 1. Verify root privileges
if [[ "$EUID" -ne 0 ]]; then
    echo "Error: Please run this script with sudo."
    exit 1
fi

# 2. Verify an active disk swap device exists
if [[ -z "$(swapon --show --noheadings)" ]]; then
    echo "No active swapfile or swap partition detected."
fi

# Configuration parameters (adjust as needed)
COMPRESSOR="zstd"       # Options: zstd (better ratio), lz4 (faster)
MAX_POOL_PERCENT="25"   # Max % of RAM zswap can use

# 3. Enable and configure zswap immediately at runtime via sysfs
echo "Applying zswap settings to the running kernel..."
if [[ -d /sys/module/zswap/parameters ]]; then
    echo "$COMPRESSOR" > /sys/module/zswap/parameters/compressor
    echo "$MAX_POOL_PERCENT" > /sys/module/zswap/parameters/max_pool_percent
    echo 1 > /sys/module/zswap/parameters/enabled
else
    echo "Error: zswap kernel module parameters not found in /sys/module/zswap/parameters."
    exit 1
fi

# 4. Make changes persistent across reboots via GRUB
GRUB_FILE="/etc/default/grub"
ZSWAP_PARAMS="zswap.enabled=1 zswap.compressor=${COMPRESSOR} zswap.max_pool_percent=${MAX_POOL_PERCENT}"

if [[ -f "$GRUB_FILE" ]]; then
    echo "Updating $GRUB_FILE for persistence..."
    cp "$GRUB_FILE" "${GRUB_FILE}.bak"

    # Remove any pre-existing zswap.* arguments to avoid duplicates
    sed -i -E 's/[[:space:]]*zswap\.[a-z_]+=[a-zA-Z0-9_]+//g' "$GRUB_FILE"

    # Append the new zswap parameters to GRUB_CMDLINE_LINUX_DEFAULT
    if grep -q '^GRUB_CMDLINE_LINUX_DEFAULT=' "$GRUB_FILE"; then
        sed -i -E "s|^(GRUB_CMDLINE_LINUX_DEFAULT=\"[^\"]*)\"|\1 ${ZSWAP_PARAMS}\"|" "$GRUB_FILE"
    else
        echo "GRUB_CMDLINE_LINUX_DEFAULT=\"${ZSWAP_PARAMS}\"" >> "$GRUB_FILE"
    fi

    # Regenerate GRUB configuration
    grub2-mkconfig -o /boot/grub2/grub.cfg
else
    echo "Warning: $GRUB_FILE not found. If you use systemd-boot, add these kernel parameters manually:"
    echo "  $ZSWAP_PARAMS"
fi

# ensure no zram
: > /etc/systemd/zram-generator.conf
swapoff /dev/zram0 || true
zramctl -r /dev/zram0 || true

# Create a Btrfs-compatible swapfile inside the /swap subvolume.
# Target size = min(free space / 4, 20GB). The old swapfile is removed *before*
# measuring free space, so df already accounts for its freed bytes.
SWAP_MAX_MB=$(( 20 * 1024 * 1024 ))
rm -f /swap/swapfile || true
FREE_BYTES=$(df --output=free -B1 -- /swap 2>/dev/null | tail -n1)
[[ -z "${FREE_BYTES:-}" ]] && FREE_BYTES=0
DESIRED_MB=$(( FREE_BYTES / 1024 / 1024 / 4 ))
(( DESIRED_MB > SWAP_MAX_MB )) && DESIRED_MB=$SWAP_MAX_MB
(( DESIRED_MB < 1 )) && DESIRED_MB=1
SWAP_SIZE="${DESIRED_MB}m"
echo "Target swap size: ${DESIRED_MB} MB (free: $(( FREE_BYTES / 1024 / 1024 )) MB)"

btrfs filesystem mkswapfile --size "$SWAP_SIZE" /swap/swapfile
swapon /swap/swapfile

# Enable it on boot
echo "/swap/swapfile none swap defaults 0 0" >> /etc/fstab

echo ""
echo "zswap is now active! Current status:"
grep -H . /sys/module/zswap/parameters/{enabled,compressor,max_pool_percent}
