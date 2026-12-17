#!/bin/bash
# llamora-post-upgrade.sh - Post-upgrade hook for Llamora
# This script runs after the main dnf upgrade in the Anaconda post-script,
# outside of the dnf lock. It auto-detects NVIDIA GPUs and installs the
# appropriate driver branch.
set -euo pipefail

log() {
    echo "[llamora-post-upgrade] $*"
}

log "Starting post-upgrade tasks..."

# --- NVIDIA Driver Auto-Installation ---

# Find the first NVIDIA VGA/3D/Display controller (Vendor 10de, PCI class 03xx)
GPU_INFO=$(lspci -nn -d 10de: | grep -E "\[(0300|0302|0380)\]:" | head -n 1 || true)

if [[ -z "$GPU_INFO" ]]; then
    log "No NVIDIA GPU detected. Skipping driver installation."
    # Continue with other post-upgrade tasks
else
    #log "Adding CUDA repositories..."
    #dnf -y config-manager addrepo --from-repofile=https://developer.download.nvidia.com/compute/cuda/repos/fedora45/x86_64/cuda-fedora45.repo || true
    #dnf -y config-manager addrepo --from-repofile=https://developer.download.nvidia.com/compute/cuda/repos/fedora44/x86_64/cuda-fedora44.repo || true

    FEDORA_VER=$(rpm -E %fedora)
    TARGET_AKMOD=""
    TARGET_CUDA=""

    # 1. Kepler (GTX 600 / most GTX 700, excluding Maxwell GTX 745/750) -> 470xx
    if echo "$GPU_INFO" | grep -Eqi "GeForce (GT|GTX) (6[0-9]{2}|7[0-36-9][0-9]|740)|Quadro K[0-9]+"; then
        TARGET_AKMOD="akmod-nvidia-470xx"
        TARGET_CUDA="xorg-x11-drv-nvidia-470xx-cuda"
        log "GPU supported by NVIDIA 470xx legacy driver branch (Kepler)."

    # 2. Maxwell (GTX 745/750/9xx) & Pascal (GTX 10xx, GT 1030, Quadro M/P series) -> 580xx
    elif echo "$GPU_INFO" | grep -Eqi "GeForce (GTX 745|GTX 750|GTX 9[0-9]{2}|GT 1030|GTX 10[0-9]{2})|TITAN (X|Xp)|Quadro [MP][0-9]+"; then
        TARGET_AKMOD="akmod-nvidia-580xx"
        TARGET_CUDA="xorg-x11-drv-nvidia-580xx-cuda"
        log "GPU supported by NVIDIA 580xx legacy driver branch (Maxwell/Pascal)."

    # 3. Turing (GTX 16xx, RTX 20xx) & newer (RTX 30xx/40xx/50xx, RTX A/Ada/Blackwell) -> Mainline
    elif echo "$GPU_INFO" | grep -Eqi "GeForce (GTX 16[0-9]{2}|RTX [2-9][0-9]{3})|TITAN RTX|Quadro RTX|RTX [A0-9]"; then
        TARGET_AKMOD="akmod-nvidia"
        TARGET_CUDA="xorg-x11-drv-nvidia-cuda"
        log "GPU supported by mainline NVIDIA driver branch."

    else
        # Fallback for workstation/datacenter cards (Tesla, T4, A100, L40, H100, etc.)
        TARGET_AKMOD="akmod-nvidia"
        TARGET_CUDA="xorg-x11-drv-nvidia-cuda"
        log "Unrecognized NVIDIA model string; defaulting to mainline driver branch."
    fi

    # Exit early if the exact required driver branch is already installed
    if [[ -n "$TARGET_AKMOD" ]] && rpm -q "$TARGET_AKMOD" &>/dev/null; then
        log "$TARGET_AKMOD is already installed. Skipping driver installation."
    elif [[ -n "$TARGET_AKMOD" ]]; then
        # Remove any mismatched NVIDIA driver branch (e.g., if a GPU was swapped or upgraded)
        if rpm -qa | grep -qE "^(akmod|xorg-x11-drv)-nvidia"; then
            log "Removing mismatched NVIDIA driver packages..."
            dnf remove -y "xorg-x11-drv-nvidia*" "akmod-nvidia*"
        fi

        # Install kernel headers, target akmod driver, and CUDA/NVDEC support
        # Resolve the exact kernel version installed inside the chroot (never use uname -r in %post)
        TARGET_KERNEL=$(rpm -q --qf "%{VERSION}-%{RELEASE}.%{ARCH}\n" kernel-core | sort -V | tail -n 1)
        log "Target chroot kernel detected: $TARGET_KERNEL"

        # Install matched kernel headers, target RPM Fusion akmod driver, and CUDA driver libs
        log "Installing RPM Fusion NVIDIA drivers and matched kernel-devel..."
        dnf -y install "kernel-devel-${TARGET_KERNEL}" kernel-headers "$TARGET_AKMOD" "$TARGET_CUDA"

        # Find the newest NVIDIA CUDA repo that actually provides cuda-toolkit
        CUDA_REPO_ID=""
        for VER in "$FEDORA_VER" "$((FEDORA_VER - 1))" "$((FEDORA_VER - 2))"; do
            REPO_URL="https://developer.download.nvidia.com/compute/cuda/repos/fedora${VER}/x86_64/cuda-fedora${VER}.repo"
            if dnf -y config-manager addrepo --overwrite --from-repofile="$REPO_URL" &>/dev/null; then
                dnf -y config-manager setopt "cuda-fedora${VER}-x86_64.exclude=nvidia-driver*,kmod-nvidia*,*dkms*"
                if dnf repoquery --available --repoid="cuda-fedora${VER}-x86_64" "cuda-toolkit" | grep -q .; then
                    CUDA_REPO_ID="cuda-fedora${VER}-x86_64"
                    log "Found cuda-toolkit in ${CUDA_REPO_ID}."
                    break
                #else
                #    log "Repo cuda-fedora${VER}-x86_64 does not contain cuda-toolkit yet; disabling."
                #    dnf -y config-manager setopt "cuda-fedora${VER}-x86_64.enabled=0"
                fi
            fi
        done

        if [[ -n "$CUDA_REPO_ID" ]]; then
            log "Installing cuda-toolkit from ${CUDA_REPO_ID}..."
            dnf -y install cuda-toolkit
        else
            log "WARNING: No NVIDIA repo with cuda-toolkit found; skipping nvcc installation."
        fi

        # Add NVIDIA's official CUDA repo for the current Fedora release, excluding conflicting drivers
        #log "Configuring NVIDIA CUDA repository for Fedora ${FEDORA_VER}..."
        #CUDA_REPO_URL="https://nvidia.com{FEDORA_VER}/x86_64/cuda-fedora${FEDORA_VER}.repo"
        #if dnf -y config-manager addrepo --overwrite --from-repofile="$CUDA_REPO_URL"; then
        #    dnf -y config-manager setopt "cuda-fedora${FEDORA_VER}-x86_64.exclude=nvidia-driver*,kmod-nvidia*,*dkms*"
        #    log "Installing cuda-toolkit (provides nvcc)..."
        #    dnf -y install cuda-toolkit
        #else
        #    log "WARNING: Failed to add CUDA repository for Fedora ${FEDORA_VER}; skipping cuda-toolkit."
        #fi

        # Build the kernel module immediately for the running kernel
        log "Building kernel module for $(uname -r)..."
        akmods --force --kernels "$(uname -r)"
        dracut --force
        
        log "NVIDIA driver installation completed."
    fi
fi

# Add other post-upgrade tasks here as needed

log "Post-upgrade tasks completed."

exit 0
