#!/usr/bin/bash
# build-and-install.sh — build the llamora-base RPM locally and install it.
#
# The spec is written for the Copr build system, which injects macros that a
# stock `rpmbuild` will not expand. This script supplies them so the package
# can be built and installed without touching the committed spec:
#   * %autorelease            -> needs `rpmautospec` (and fedora-rpm-macros)
#   * {{{ git_dir_pack }}}     -> substituted with the SOURCES tarball path
#   * {{{ git_dir_vcs }}}      -> substituted with the BUILD tree path
#   ({{{ git_dir_setup_macro }}} is only a %setup comment and needs nothing.)
#
# Then it installs with `rpm ... --nosignature`: rpm 6.1 (the Rust rewrite)
# aborts the transaction on a missing GPG signature before %post runs, so the
# flag is required. --nodeps skips the large firmware/app Requires list.
#
# Usage:
#   ./build-and-install.sh            # build + install (needs root to install)
#   ./build-and-install.sh --no-install   # build only
#   ./build-and-install.sh --no-deps      # skip dependency installation
#
# Env overrides (optional):
#   RPMBUILD_ROOT  where to stage rpmbuild dirs (default: /tmp/rpmbuild)
#   NO_INSTALL=1   build only
#   NO_DEPS=1      do not attempt to install missing build deps

set -euo pipefail

# ---- flags -------------------------------------------------------------------
# The usage block above advertises --no-install / --no-deps; parse them into
# the same variables the rest of the script reads. Unknown args are an error
# rather than silently ignored (a typo'd --no-install would otherwise build
# and then fail the root check).
NO_INSTALL="${NO_INSTALL:-0}"
NO_DEPS="${NO_DEPS:-0}"
for arg in "$@"; do
    case "$arg" in
        --no-install) NO_INSTALL=1 ;;
        --no-deps)    NO_DEPS=1 ;;
        *) echo "error: unknown argument: $arg" >&2; exit 1 ;;
    esac
done

# ---- locate repo + resolve version -----------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

SPEC="llamora-base.spec"
[ -f "${SPEC}" ] || { echo "error: ${SPEC} not found" >&2; exit 1; }

VERSION="$(grep -E '^Version:' "${SPEC}" | awk '{print $2}')"
[ -n "${VERSION}" ] || { echo "error: could not read Version: from ${SPEC}" >&2; exit 1; }

RPMBUILD_ROOT="${RPMBUILD_ROOT:-/tmp/rpmbuild}"
SPECS="${RPMBUILD_ROOT}/SPECS"
SOURCES="${RPMBUILD_ROOT}/SOURCES"

echo ">>> llamora-base ${VERSION}"
echo ">>> rpmbuild root: ${RPMBUILD_ROOT}"

# ---- dependencies -----------------------------------------------------------
# Tools that supply the macros rpmbuild otherwise lacks.
MACRO_PKGS=("rpmautospec" "fedora-rpm-macros")
# Build-time deps of the spec (ksystemstats plugin + autocomplete-rs compile
# in %build).
BUILD_PKGS=(
    "cmake" "gcc-c++" "extra-cmake-modules" "qt6-qtbase-devel"
    "kf6-kcoreaddons-devel" "kf6-ki18n-devel" "libksysguard-devel"
    "lm_sensors-devel" "systemd-rpm-macros" "cargo"
)

missing_pkgs() {
    local -a pkgs=("$@") found=() p
    for p in "${pkgs[@]}"; do
        rpm -q "$p" >/dev/null 2>&1 || found+=("$p")
    done
    printf '%s\n' "${found[@]:-}"
}

if [ "${NO_DEPS:-0}" != "1" ] && [ "$(id -u)" -eq 0 ]; then
    miss="$(missing_pkgs "${MACRO_PKGS[@]}" "${BUILD_PKGS[@]}")"
    if [ -n "${miss}" ]; then
        echo ">>> installing missing build dependencies:"
        sudo dnf install -y ${miss}
    else
        echo ">>> all build dependencies already present."
    fi
else
    echo ">>> skipping dependency installation (root required or --no-deps)."
fi

# ---- build the correctly-prefixed source tarball ---------------------------
# %prep does `tar -xzf %{SOURCE0} --strip-components=1`, which strips ONE
# leading dir. `--prefix=''` flattens the real top-level dirs (data/, scripts/,
# plugins/), breaking `%build`. Use the version as the single prefix instead.
# Archive the whole WORKING TREE -- tracked AND untracked files, no git
# required -- minus VCS metadata and local build artifacts, so local edits
# build without a commit. A single top-level prefix dir keeps %prep's
# --strip-components=1 working. The tarball is written straight into SOURCES/
# and overwritten on every run, so nothing is left behind elsewhere.
mkdir -p "${SPECS}" "${SOURCES}"
TARBALL="${SOURCES}/llamora-base-${VERSION}.tar.gz"
(
  cd "${SCRIPT_DIR}"
  tar -czf "${TARBALL}" \
      --transform "s|^|llamora-base-${VERSION}/|" \
      --exclude-vcs \
      --exclude="./build" \
      --exclude="./plugins/ksystemstats-llamacpp/build" \
      --exclude="./autocomplete-rs/target" \
      --exclude="*.rpm" \
      --exclude="*.tar.gz" \
      .
)

# ---- stage the spec and inject the Copr placeholders ------------------------
# Copy then substitute in the SPECS copy only — never commit a hardcoded
# tarball path. git_dir_setup_macro is only a %setup comment and needs nothing.
spec_copy="${SPECS}/${SPEC}"
cp "${SPEC}" "${spec_copy}"
sed -i \
    -e "s|{{{ git_dir_pack }}}|${SOURCES}/llamora-base-${VERSION}.tar.gz|g" \
    -e "s|{{{ git_dir_vcs }}}|${RPMBUILD_ROOT}/BUILD/llamora-base-vcs|g" \
    "${spec_copy}"

# ---- build ------------------------------------------------------------------
# `_topdir` defaults to $HOME/rpmbuild and ignores the RPMBUILD_ROOT env var,
# so pass it explicitly: rpmbuild then writes SOURCES/SPECS and RPMS/SRPMS all
# under RPMBUILD_ROOT, matching where the tarball and spec were staged.
cd "${SPECS}"
# --nodeps only under --no-deps: the BuildRequires gate stays on for managed
# builds (deps auto-installed above as root), but an opted-out build (e.g. a
# dev machine whose toolchain comes from rustup rather than RPMs) must not be
# blocked by it. --nodeps here skips the *build* dependency check only; the
# runtime Requires are still recorded in the RPM.
extra_rpmbuild_args=()
if [ "${NO_DEPS:-0}" = "1" ]; then
    extra_rpmbuild_args+=(--nodeps)
fi
rpmbuild -ba "${extra_rpmbuild_args[@]}" --define "_topdir ${RPMBUILD_ROOT}" "${SPEC}"
cd - >/dev/null

SRC_RPM="${RPMBUILD_ROOT}/SRPMS/llamora-base-${VERSION}-*.src.rpm"
# Only the binary RPM matches (debuginfo/debugsource carry a different name
# prefix). Use find, not `ls | head`, so pipefail/SIGPIPE can't abort here.
BIN_RPM="$(find "${RPMBUILD_ROOT}/RPMS/x86_64/" -maxdepth 1 \
        -name "llamora-base-${VERSION}-*.x86_64.rpm" \
        ! -name '*-debuginfo*' ! -name '*-debugsource*' 2>/dev/null)"
[ -n "${BIN_RPM}" ] || { echo "error: rpmbuild produced no binary RPM" >&2; exit 1; }

echo ">>> SRPM: ${SRC_RPM}"
echo ">>> RPM:  ${BIN_RPM}"

# ---- install ----------------------------------------------------------------
if [ "${NO_INSTALL:-0}" = "1" ]; then
    echo ">>> --no-install: skipping install."
    exit 0
fi
[ "$(id -u)" -eq 0 ] || { echo "error: install needs root" >&2; exit 1; }

echo ">>> installing ${BIN_RPM}"
# -U (upgrade), not -i (install): with -i --force, installing a newer version
# over an existing one can leave BOTH versions in the rpmdb (seen with
# 0.1.9 -> 0.1.10). -U cleanly replaces the old version; --replacepkgs still
# allows reinstalling the identical version.
rpm -Uvh \
    --nodeps \
    --force \
    --replacefiles \
    --replacepkgs \
    --nosignature \
    "${BIN_RPM}"

echo ">>> done:"
echo "    rpm -q llamora-base"
echo "    systemctl status llama-server.service --no-pager"
