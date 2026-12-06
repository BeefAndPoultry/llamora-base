#!/usr/bin/env bash
set -euo pipefail

# ── Constants ────────────────────────────────────────────────────────────────
COMPRESSOR="zstd"
MAX_POOL_PERCENT="25"
ZSWAP_PARAMS="zswap.enabled=1 zswap.compressor=${COMPRESSOR} zswap.max_pool_percent=${MAX_POOL_PERCENT}"

SWAP_MAX_MB=$(( 24 * 1024 )) # 24,576 MB (24 GiB)
SWAP_MIN_MB=1024             # don't create a swapfile smaller than 1 GiB

# ── Runtime state (populated by parse_args / detect_chroot / resolve_paths) ──
DRY_RUN=0
SWAP_DIR_OVERRIDE=""
CHECK_PATH_OVERRIDE=""
SWAP_DIR="/swap"
CHECK_PATH=""
IN_CHROOT=0

# ── Usage ────────────────────────────────────────────────────────────────────
usage() {
    cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --dry-run            Print the desired swap size in MB and exit; make no changes.
  --swap-dir PATH      Where the swapfile should live (default: /swap).
  --check-path PATH    Path used to detect free space (defaults to --swap-dir,
                       falling back to / if that yields nothing).
  -h, --help           Show this help and exit.
EOF
}

# ── Debug helper ─────────────────────────────────────────────────────────────
# Emits diagnostic messages to stderr. Must NEVER write to stdout — stdout is
# reserved for machine-readable output (the swap size in --dry-run mode) and
# must not be polluted by debug output.
debug() {
    echo "[install-zswap] $*" >&2
}

# ── Argument parsing ─────────────────────────────────────────────────────────
parse_args() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dry-run)
                DRY_RUN=1
                shift
                ;;
            --swap-dir)
                SWAP_DIR_OVERRIDE="${2:-}"
                shift 2
                ;;
            --check-path)
                CHECK_PATH_OVERRIDE="${2:-}"
                shift 2
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            *)
                echo "Error: unknown argument '$1'" >&2
                usage >&2
                exit 1
                ;;
        esac
    done

    if [[ -n "$SWAP_DIR_OVERRIDE" && ! -d "$SWAP_DIR_OVERRIDE" ]]; then
        echo "Error: --swap-dir '${SWAP_DIR_OVERRIDE}' is not an existing directory." >&2
        exit 1
    fi
    if [[ -n "$CHECK_PATH_OVERRIDE" && ! -d "$CHECK_PATH_OVERRIDE" ]]; then
        echo "Error: --check-path '${CHECK_PATH_OVERRIDE}' is not an existing directory." >&2
        exit 1
    fi
    if [[ "$DRY_RUN" -eq 0 && "$EUID" -ne 0 ]]; then
        echo "Error: Please run this script as root (or use --dry-run to only report the size)." >&2
        exit 1
    fi
}

# ── Environment detection ────────────────────────────────────────────────────
# Detects whether we are running inside an Anaconda/container chroot by
# comparing PID 1's mountinfo with our own.
detect_chroot() {
    if ! cmp -s /proc/1/mountinfo /proc/self/mountinfo 2>/dev/null; then
        IN_CHROOT=1
    fi
    debug "Running in chroot: ${IN_CHROOT} (1 = Anaconda/container chroot)"
}

# ── Debug snapshot ───────────────────────────────────────────────────────────
# Prints a snapshot of the mount/free-space view. Best-effort only: this script
# runs inside the Anaconda %post chroot, where some tools may be absent, and a
# diagnostic failure must never abort the setup.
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

# ── Path resolution ──────────────────────────────────────────────────────────
# Resolves where the swapfile goes and which path free space is measured on.
# Defaults: swapfile in /swap (created as a btrfs subvolume if needed), free
# space measured on the swap dir with / as fallback. Both can be overridden
# for testing on machines without a /swap subvolume.
resolve_paths() {
    if [[ -n "$SWAP_DIR_OVERRIDE" ]]; then
        SWAP_DIR="$SWAP_DIR_OVERRIDE"
        debug "Swap directory overridden to ${SWAP_DIR}"
    else
        SWAP_DIR=/swap
    fi
    if [[ -n "$CHECK_PATH_OVERRIDE" ]]; then
        CHECK_PATH="$CHECK_PATH_OVERRIDE"
    else
        CHECK_PATH="$SWAP_DIR"
    fi
}

# ── Free space detection ─────────────────────────────────────────────────────
# Detects free space using multiple methods since df --output=free -B1 may fail
# inside the Anaconda %post chroot even when plain df -h works fine.
# Tries: classic df parsing, then stat filesystem free blocks, then df -h.
get_free_bytes() {
    local path="$1"
    local method=""
    local bytes=""

    # Method 1: Classic df parsing (works in chroot when --output=free doesn't)
    # Column 4 is "Available" in df output
    method="df -B1 ${path}"
    bytes=$(df -B1 "$path" 2>/dev/null | awk 'NR==2 {print $4}' | tr -d '[:space:]' || echo "")
    if [[ -n "$bytes" ]] && [[ "$bytes" =~ ^[0-9]+$ ]] && (( bytes > 0 )); then
        debug "Free space via ${method}: ${bytes}"
        echo "$bytes"
        return 0
    fi
    debug "Free space via ${method} failed: '${bytes}'"

    # Method 2: stat filesystem info (free blocks * fundamental block size)
    # %b = free blocks, %S = fundamental block size; evaluate as arithmetic.
    method="stat -f -c '%b*%S' ${path}"
    bytes=$(stat -f -c '%b*%S' "$path" 2>/dev/null || echo "")
    if [[ "$bytes" =~ ^[0-9*]+$ ]]; then
        bytes=$(( bytes ))
    else
        bytes=""
    fi
    if [[ -n "$bytes" ]] && [[ "$bytes" =~ ^[0-9]+$ ]] && (( bytes > 0 )); then
        debug "Free space via ${method}: ${bytes}"
        echo "$bytes"
        return 0
    fi
    debug "Free space via ${method} failed: '${bytes}'"

    # Method 3: df with human-readable output and parse the 'Avail' column
    method="df -h ${path} (parse Avail column)"
    local avail_h
    avail_h=$(df -h "$path" 2>/dev/null | awk 'NR==2 {print $4}' | tr -d '[:space:]' || echo "")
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

# ── RAM detection ────────────────────────────────────────────────────────────
# Detects total RAM in MB from /proc/meminfo (MemTotal, in kB).
# Sets the global RAM_MB variable (0 if detection fails).
get_ram_mb() {
    local mem_total_kb=""
    mem_total_kb=$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || echo "")
    if [[ "$mem_total_kb" =~ ^[0-9]+$ ]] && (( mem_total_kb > 0 )); then
        RAM_MB=$(( mem_total_kb / 1024 ))
        debug "RAM detected: ${RAM_MB} MB"
    else
        RAM_MB=0
        debug "RAM detection failed; not applying the RAM cap"
    fi
}

# ── Swap sizing ──────────────────────────────────────────────────────────────
# Detects free space and computes the desired swapfile size in MB.
# Target = min(free_space / 10, 24 GiB, RAM size), clamped to [1 GiB, free space].
# Sets the global DESIRED_MB variable.
compute_swap_size() {
    local free_bytes

    free_bytes=$(get_free_bytes "$CHECK_PATH")
    if [[ ! "$free_bytes" =~ ^[0-9]+$ ]] || (( free_bytes == 0 )); then
        if [[ "$CHECK_PATH" != "/" ]]; then
            debug "Trying / as fallback for free space detection"
            free_bytes=$(get_free_bytes "/")
        fi
    fi
    if [[ ! "$free_bytes" =~ ^[0-9]+$ ]]; then
        free_bytes=0
    fi

    FREE_BYTES=$free_bytes
    FREE_MB=$(( FREE_BYTES / 1024 / 1024 ))

    get_ram_mb

    DESIRED_MB=$(( FREE_BYTES / 1024 / 1024 / 10 ))
    if (( DESIRED_MB > SWAP_MAX_MB )); then
        DESIRED_MB=$SWAP_MAX_MB
    fi
    # Never make swap bigger than RAM.
    if (( RAM_MB > 0 && DESIRED_MB > RAM_MB )); then
        DESIRED_MB=$RAM_MB
    fi
    if (( DESIRED_MB < SWAP_MIN_MB )); then
        DESIRED_MB=$SWAP_MIN_MB
    fi

    # Never demand more than what is actually free (mkswapfile would fail).
    if (( DESIRED_MB > FREE_MB )); then
        DESIRED_MB=$FREE_MB
    fi

    debug "Swap sizing: free=${FREE_MB} MB, ram=${RAM_MB} MB, desired=${DESIRED_MB} MB, min=${SWAP_MIN_MB} MB, max=${SWAP_MAX_MB} MB"
}

# ── Zram teardown ────────────────────────────────────────────────────────────
# Disables zram-generator so zram doesn't compete with zswap, and tears down
# the active zram device when not in chroot.
disable_zram() {
    # 1. Disable zram-generator so zram doesn't compete with zswap
    mkdir -p /etc/systemd
    : > /etc/systemd/zram-generator.conf
    if [[ "$IN_CHROOT" -eq 0 ]]; then
        swapoff /dev/zram0 2>/dev/null || true
        zramctl -r /dev/zram0 2>/dev/null || true
    fi
}

# ── Runtime zswap activation ─────────────────────────────────────────────────
# Applies zswap settings to the running kernel via sysfs. Only done when NOT
# inside the %post chroot (sysfs won't reflect the target system there).
apply_zswap_runtime() {
    if [[ "$IN_CHROOT" -eq 0 && -d /sys/module/zswap/parameters ]]; then
        echo "Applying zswap settings to running kernel..."
        echo "$COMPRESSOR" > /sys/module/zswap/parameters/compressor || true
        echo "$MAX_POOL_PERCENT" > /sys/module/zswap/parameters/max_pool_percent || true
        echo 1 > /sys/module/zswap/parameters/enabled || true
    fi
}

# ── Zswap persistence ────────────────────────────────────────────────────────
# Persists zswap kernel parameters across reboots (Fedora GRUB + BLS).
# Updates /etc/default/grub, /etc/kernel/cmdline, grubby, and regenerates grub.cfg.
persist_zswap_params() {
    local grub_file="/etc/default/grub"

    if [[ -f "$grub_file" ]]; then
        cp "$grub_file" "${grub_file}.bak"
        sed -i -E 's/[[:space:]]*zswap\.[a-z_]+=[a-zA-Z0-9_]+//g' "$grub_file"

        if grep -q '^GRUB_CMDLINE_LINUX=' "$grub_file"; then
            sed -i -E "s|^(GRUB_CMDLINE_LINUX=\"[^\"]*)\"|\1 ${ZSWAP_PARAMS}\"|" "$grub_file"
        else
            echo "GRUB_CMDLINE_LINUX=\"${ZSWAP_PARAMS}\"" >> "$grub_file"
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
}

# ── Swapfile creation ────────────────────────────────────────────────────────
# Creates a Btrfs swapfile at ${SWAP_DIR}/swapfile with the computed size,
# adds an fstab entry, and enables it via swapon (unless in chroot).
create_swapfile() {
    debug "Root filesystem is btrfs; ensuring swap subvolume at ${SWAP_DIR}"

    if [[ "$SWAP_DIR" == "/swap" && ! -d "$SWAP_DIR" ]]; then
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

    if (( DESIRED_MB < SWAP_MIN_MB && FREE_MB < SWAP_MIN_MB )); then
        echo "Not enough free space for a ${SWAP_MIN_MB} MiB swapfile (free: ${FREE_MB} MB); skipping swapfile." >&2
        return 0
    fi

    local swap_size="${DESIRED_MB}m"
    echo "Creating Btrfs swapfile of ${swap_size} (free space: ${FREE_MB} MB)..."
    debug "Running: btrfs filesystem mkswapfile --size ${swap_size} --uuid clear ${SWAP_DIR}/swapfile"
    btrfs filesystem mkswapfile --size "$swap_size" --uuid clear "$SWAP_DIR/swapfile"

    if ! grep -q "^${SWAP_DIR}/swapfile[[:space:]]" /etc/fstab; then
        echo "${SWAP_DIR}/swapfile none swap defaults 0 0" >> /etc/fstab
    fi

    # Only swapon when NOT inside Anaconda %post chroot
    if [[ "$IN_CHROOT" -eq 0 ]]; then
        swapon "$SWAP_DIR/swapfile"
    fi
}

# ── Main ─────────────────────────────────────────────────────────────────────
main() {
    parse_args "$@"
    detect_chroot
    resolve_paths

    # Compute the swap size (always, even in dry-run mode).
    compute_swap_size

    # --dry-run: report the computed size on stdout and change nothing.
    if [[ "$DRY_RUN" -eq 1 ]]; then
        echo "$DESIRED_MB"
        exit 0
    fi

    # Apply zswap configuration (only on real runs).
    disable_zram
    apply_zswap_runtime
    persist_zswap_params

    # Create the swapfile if the root filesystem is btrfs.
    if [[ "$(stat -f -c %T /)" == "btrfs" ]]; then
        create_swapfile
    fi
}

main "$@"