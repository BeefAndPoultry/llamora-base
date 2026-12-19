#!/bin/bash
#
# build-llama-cpp-cuda.sh — install the NVIDIA CUDA toolkit and build
# llama.cpp with the CUDA backend.
#
#   1. Verify an NVIDIA GPU + driver are present (nvidia-smi).
#   2. Configure the NVIDIA CUDA dnf repository. NVIDIA publishes repos per
#      Fedora release, but not every release has the toolkit yet (e.g. the
#      fedora45 repo currently carries only datacenter-gpu-manager packages),
#      so we probe from the current release downward for the newest repo that
#      actually contains cuda-nvcc packages.
#   3. Install a minimal toolkit matching the driver's CUDA UMD version
#      (nvcc + cudart + cublas + nvml-devel for nvml.h).
#   4. Configure and build llama.cpp with -DGGML_CUDA=ON, restricted to this
#      machine's GPU compute capability so the build is much faster.
#   5. Install the built binaries + libraries to $INSTALL_PREFIX (default
#      /usr/local, which precedes /usr in PATH), and symlink them over any
#      same-named binaries owned by the llama-cpp RPM in /usr/bin and
#      /usr/sbin (moving the packaged files aside as <name>.rpmorig) so the
#      CUDA build takes priority everywhere, including the hardcoded
#      /usr/bin/llama-server path used by llama-server.service. The build
#      carries an install RPATH so its own libraries in $INSTALL_PREFIX/lib64
#      win over the RPM's /usr/lib64/llama-cpp directory.
#
# The script is idempotent: re-running it only reinstalls what is missing and
# does an incremental rebuild.
#
# Usage:
#   ./build-llama-cpp-cuda.sh
#
# Env overrides (optional):
#   LLAMA_CPP_DIR  path to the llama.cpp source tree
#                  (default: ~/Documents/llama.cpp)
#   BUILD_DIR      cmake build directory, relative to the source tree
#                  (default: build)
#   JOBS           parallel build jobs (default: nproc)
#   INSTALL_PREFIX install prefix for the built binaries
#                  (default: /usr/local)
#   NO_INSTALL=1   build only, do not install

set -euo pipefail

# Default to the invoking user's home when run via sudo (otherwise $HOME is
# root's and the source tree would not be found).
DEFAULT_USER_HOME="$HOME"
if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
    DEFAULT_USER_HOME="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
fi

LLAMA_CPP_DIR="${LLAMA_CPP_DIR:-$DEFAULT_USER_HOME/Documents/llama.cpp}"
BUILD_DIR="${BUILD_DIR:-build}"
JOBS="${JOBS:-$(nproc)}"
INSTALL_PREFIX="${INSTALL_PREFIX:-/usr/local}"
NO_INSTALL="${NO_INSTALL:-}"

CUDA_REPO_DIR="/etc/yum.repos.d"
CUDA_REPO_URL="https://developer.download.nvidia.com/compute/cuda/repos"

log() { echo "build-llama-cpp-cuda: $*"; }
die() { echo "build-llama-cpp-cuda: ERROR: $*" >&2; exit 1; }

# ---- helpers ----------------------------------------------------------------

# Run a command as root (via sudo unless already root).
as_root() {
    if [[ $EUID -eq 0 ]]; then "$@"; else sudo "$@"; fi
}

# Fetch the primary metadata of a CUDA repo and print its package names.
# Returns non-zero if the repo does not exist.
repo_package_names() {
    local fedora_ver="$1"
    local base="$CUDA_REPO_URL/fedora${fedora_ver}/x86_64"
    local repomd primary
    repomd="$(curl -fsSL --connect-timeout 10 "$base/repodata/repomd.xml")" || return 1
    primary="$(grep -oE 'repodata/[a-f0-9]+-primary\.xml\.gz' <<<"$repomd" | head -1)"
    [[ -n "$primary" ]] || return 1
    curl -fsSL --connect-timeout 30 "$base/$primary" | zcat |
        grep -oE '<name>[^<]+</name>' | sed 's/<[^>]*>//g' | sort -u
}

# ---- 1. sanity checks -------------------------------------------------------

command -v nvidia-smi >/dev/null 2>&1 ||
    die "nvidia-smi not found; is the NVIDIA driver installed?"
command -v cmake >/dev/null 2>&1 || die "cmake not found; install cmake first."
[[ -d "$LLAMA_CPP_DIR/.git" || -f "$LLAMA_CPP_DIR/CMakeLists.txt" ]] ||
    die "llama.cpp source tree not found at $LLAMA_CPP_DIR"

GPU_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
DRIVER_CUDA="$(nvidia-smi | grep -oE 'CUDA UMD Version: [0-9]+\.[0-9]+' |
    awk '{print $4}' | head -1)"
log "GPU: $GPU_NAME"
log "Driver CUDA (UMD) version: ${DRIVER_CUDA:-unknown}"

# Compute capability of the first GPU, e.g. "7.5" -> 75, for
# CMAKE_CUDA_ARCHITECTURES. Leave empty if it cannot be determined.
CC="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -1 | tr -d '.')"
[[ "$CC" =~ ^[0-9]+$ ]] || CC=""
[[ -n "$CC" ]] && log "GPU compute capability: sm_$CC"

# ---- 2. pick and configure the CUDA repo ------------------------------------

# Probe fedora releases from the current one downward for a repo that carries
# the toolkit (cuda-nvcc), not just DCGM/monitoring packages.
FEDORA_VER="$(rpm -E '%fedora' 2>/dev/null || echo 0)"
CUDA_FEDORA_VER=""
CUDA_PKG_NAMES=""
for ((v=FEDORA_VER; v>=40; v--)); do
    log "probing NVIDIA fedora$v repo for the CUDA toolkit..."
    if names="$(repo_package_names "$v")" &&
       grep -q '^cuda-nvcc-' <<<"$names"; then
        CUDA_FEDORA_VER="$v"
        CUDA_PKG_NAMES="$names"
        break
    fi
done
[[ -n "$CUDA_FEDORA_VER" ]] ||
    die "no NVIDIA CUDA repo with a toolkit found (probed fedora${FEDORA_VER}..fedora40)"
log "using NVIDIA repo: fedora${CUDA_FEDORA_VER}"

REPO_FILE="$CUDA_REPO_DIR/cuda-fedora${CUDA_FEDORA_VER}.repo"
if [[ ! -f "$REPO_FILE" ]]; then
    # Use NVIDIA's own repo file so the GPG key URL is always correct.
    log "adding repo file $REPO_FILE"
    as_root curl -fsSL \
        "$CUDA_REPO_URL/fedora${CUDA_FEDORA_VER}/x86_64/cuda-fedora${CUDA_FEDORA_VER}.repo" \
        -o "$REPO_FILE"
fi

# ---- 3. install the toolkit --------------------------------------------------

if command -v nvcc >/dev/null 2>&1 || [[ -x /usr/local/cuda/bin/nvcc ]]; then
    log "nvcc already present, skipping toolkit install"
else
    # Prefer the toolkit version matching the driver's CUDA UMD version so the
    # runtime libraries are not newer than the driver supports. The NVIDIA
    # Fedora repos publish version-suffixed package names only (e.g.
    # cuda-nvcc-13-5-0 for CUDA 13.5) — there is no plain cuda-nvcc meta
    # package — so resolve the exact name from the probed package list.
    NVCC_PKG=""
    if [[ -n "$DRIVER_CUDA" ]]; then
        NVCC_PKG="$(grep -E "^cuda-nvcc-${DRIVER_CUDA/./-}(-[0-9]+)?$" <<<"$CUDA_PKG_NAMES" | head -1)" || true
    fi
    if [[ -z "$NVCC_PKG" ]]; then
        # Fall back to the newest toolkit version published in the repo.
        NVCC_PKG="$(grep -E '^cuda-nvcc-[0-9]+-[0-9]+(-[0-9]+)?$' <<<"$CUDA_PKG_NAMES" | sort -V | tail -1)" || true
    fi
    [[ -n "$NVCC_PKG" ]] || NVCC_PKG="cuda-nvcc"
    suffix="${NVCC_PKG#cuda-nvcc}"          # e.g. "-13-5" or ""
    log "installing toolkit packages: $NVCC_PKG cuda-cudart-devel${suffix} libcublas-devel${suffix} cuda-nvml-devel${suffix}"
    as_root dnf install -y --skip-unavailable --disablerepo='*' \
        --enablerepo="cuda-fedora${CUDA_FEDORA_VER}-x86_64" \
        "$NVCC_PKG" \
        "cuda-cudart-devel${suffix}" \
        "libcublas-devel${suffix}" \
        "cuda-nvml-devel${suffix}"
fi

export PATH="/usr/local/cuda/bin:${PATH}"
export NVCC_PREPEND_FLAGS='-allow-unsupported-compiler'
command -v nvcc >/dev/null 2>&1 ||
    die "nvcc still not available after toolkit install (check the dnf install step above)"
nvcc --version | tail -2

# ---- 4. configure and build llama.cpp -----------------------------------------

# CMAKE_INSTALL_RPATH makes the installed binaries load their own libraries
# from $INSTALL_PREFIX/lib64 instead of the llama-cpp RPM's /usr/lib64/llama-cpp.
CMAKE_ARGS=(cmake -B "$BUILD_DIR" -S "$LLAMA_CPP_DIR" -DGGML_CUDA=ON
    -DCMAKE_INSTALL_RPATH="$INSTALL_PREFIX/lib64")
[[ -n "$CC" ]] && CMAKE_ARGS+=(-DCMAKE_CUDA_ARCHITECTURES="$CC")

log "configuring: ${CMAKE_ARGS[*]}"
(cd "$LLAMA_CPP_DIR" && "${CMAKE_ARGS[@]}")

log "building with -j$JOBS"
(cd "$LLAMA_CPP_DIR" && cmake --build "$BUILD_DIR" --config Release -j "$JOBS")

# ---- 5. install, taking priority over the llama-cpp RPM ----------------------

if [[ -n "$NO_INSTALL" ]]; then
    log "NO_INSTALL set, skipping install"
    exit 0
fi

log "installing to $INSTALL_PREFIX"
as_root cmake --install "$LLAMA_CPP_DIR/$BUILD_DIR" --prefix "$INSTALL_PREFIX"

# Symlink our binaries over any same-named packaged ones so the CUDA build
# wins for absolute-path callers (llama-server.service execs
# /usr/bin/llama-server) as well. The packaged file is preserved as
# <name>.rpmorig; a future RPM update would replace the symlink, so re-run
# this script after updating the llama-cpp package.
shopt -s nullglob
for src in "$INSTALL_PREFIX"/bin/*; do
    name="$(basename "$src")"
    [[ -x "$src" ]] || continue
    for dir in /usr/bin /usr/sbin; do
        tgt="$dir/$name"
        [[ -e "$tgt" || -L "$tgt" ]] || continue
        [[ "$(readlink -f "$tgt")" == "$(readlink -f "$src")" ]] && continue
        if [[ -f "$tgt" && ! -L "$tgt" && ! -e "$tgt.rpmorig" ]]; then
            as_root mv "$tgt" "$tgt.rpmorig"
            log "moved packaged binary aside: $tgt -> $tgt.rpmorig"
        fi
        as_root ln -sfn "$src" "$tgt"
        log "linked $tgt -> $src"
    done
done

# Sanity check: the installed server must resolve its libraries from
# $INSTALL_PREFIX/lib64, not from the RPM's Vulkan build.
if ! ldd "$INSTALL_PREFIX/bin/llama-server" | grep -q "$INSTALL_PREFIX/lib64/libllama"; then
    die "installed llama-server does not use libraries from $INSTALL_PREFIX/lib64"
fi

# Restart the service so the running server picks up the new binary.
if systemctl is-active --quiet llama-server; then
    log "restarting llama-server.service"
    as_root systemctl restart llama-server
fi

log "done: $INSTALL_PREFIX/bin/llama-server"
