#!/bin/bash
# llamora-post-upgrade.sh - Post-upgrade hook for Llamora
# This script runs after the main dnf upgrade in the Anaconda post-script,
# outside of the dnf lock. It auto-detects NVIDIA GPUs and installs the
# appropriate driver branch using RPM Fusion's modalias-based provides.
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
    # Extract the 4-digit PCI Device ID (e.g., 13c2 for GTX 970)
    DEVICE_ID=$(echo "$GPU_INFO" | grep -oP '\[10de:\K[0-9a-fA-F]{4}')
    MODALIAS="pci:v000010DEd0000${DEVICE_ID^^}sv00000000sd00000000bc03sc00i00"

    log "Detected NVIDIA GPU: $GPU_INFO (Device ID: $DEVICE_ID)"

    # Determine the right driver branch using RPM Fusion's modalias provides
    TARGET_AKMOD=""
    TARGET_CUDA=""

    if dnf repoquery --quiet --whatprovides "modalias(${MODALIAS})" 2>/dev/null | grep -q "^xorg-x11-drv-nvidia-kmodsrc-3:"; then
        # Supported by current mainline driver (Turing / GTX 16xx / RTX 20xx-50xx)
        TARGET_AKMOD="akmod-nvidia"
        TARGET_CUDA="xorg-x11-drv-nvidia-cuda"
        log "GPU supported by mainline NVIDIA driver branch."
    elif dnf repoquery --quiet --whatprovides "modalias(${MODALIAS})" 2>/dev/null | grep -q "nvidia-580xx"; then
        # Supported by 580xx legacy branch (Maxwell GTX 970 / Pascal GTX 10xx)
        TARGET_AKMOD="akmod-nvidia-580xx"
        TARGET_CUDA="xorg-x11-drv-nvidia-580xx-cuda"
        log "GPU supported by NVIDIA 580xx legacy driver branch."
    elif dnf repoquery --quiet --whatprovides "modalias(${MODALIAS})" 2>/dev/null | grep -q "nvidia-470xx"; then
        # Supported by 470xx legacy branch (Kepler GTX 600/700)
        TARGET_AKMOD="akmod-nvidia-470xx"
        TARGET_CUDA="xorg-x11-drv-nvidia-470xx-cuda"
        log "GPU supported by NVIDIA 470xx legacy driver branch."
    else
        log "ERROR: No matching RPM Fusion NVIDIA driver found for Device ID $DEVICE_ID." >&2
        # Don't exit with error here, just log and continue with other tasks
    fi

    # Exit early if the exact required driver branch is already installed
    if [[ -n "$TARGET_AKMOD" ]] && rpm -q "$TARGET_AKMOD" &>/dev/null; then
        log "$TARGET_AKMOD is already installed. Skipping driver installation."
    elif [[ -n "$TARGET_AKMOD" ]]; then
        # Add RPM Fusion repositories
        log "Adding RPM Fusion repositories..."
        dnf config-manager -y addrepo --from-repofile=https://download1.rpmfusion.org/free/fedora/rpmfusion-free-release-$(rpm -E %fedora).noarch.repo
        dnf config-manager -y addrepo --from-repofile=https://download1.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-$(rpm -E %fedora).noarch.repo
        
        # Add NVIDIA CUDA repositories
        #log "Adding NVIDIA CUDA repositories..."
        #dnf config-manager -y addrepo --from-repofile=https://developer.download.nvidia.com/compute/cuda/repos/fedora$(rpm -E %fedora)/x86_64/cuda-fedora$(rpm -E %fedora).repo

        # Remove any mismatched NVIDIA driver branch (e.g., if a GPU was swapped or upgraded)
        if rpm -qa | grep -qE "^(akmod|xorg-x11-drv)-nvidia"; then
            log "Removing mismatched NVIDIA driver packages..."
            dnf remove -y "xorg-x11-drv-nvidia*" "akmod-nvidia*"
        fi

        # Install kernel headers, target akmod driver, and CUDA/NVDEC support
        log "Installing NVIDIA drivers and kernel headers..."
        dnf install -y kernel-devel kernel-headers "$TARGET_AKMOD" "$TARGET_CUDA" cuda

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