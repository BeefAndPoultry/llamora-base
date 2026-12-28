#!/bin/bash
# Create desktop shortcuts for the Llamora agentic layer.
#
# These shortcuts are intentionally NOT shipped inside the image overlay (root/):
# they only exist once this script has run during first boot, so every user gets
# consistent entries that point at the API key, server URL and agent that were
# generated on this particular machine.
#
# Usage: create-shortcuts.sh <destination-directory>
#   The destination is where the four .desktop files are written. Common targets:
#     /etc/skel/Desktop         # new users get them on their Desktop after install
#     /usr/share/applications   # register them in the application launcher (all users)
#     ~/Desktop                 # current user's live Desktop (e.g. the running live user)
#
# If the destination basename is "Desktop", each entry is chmod +x so a double
# click on the desktop does not prompt to mark it executable; in applications/
# that mode bit is unnecessary and left off.
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: $0 <destination-directory>" >&2
    echo "Examples:" >&2
    echo "  $0 /etc/skel/Desktop" >&2
    echo "  $0 /usr/share/applications" >&2
    echo "  $0 ~/Desktop" >&2
    exit 1
fi

DEST="$1"
# Expand a literal leading ~ so callers passing ~/Desktop work even when the
# expansion was left to this script (the caller may already expand it, in which
# case this is a no-op).
case "${DEST}" in
    ~/*) DEST="${HOME}/${DEST#~/}" ;;
esac

# Expand/verify the destination. A missing directory is fine here (callers pass
# targets like /etc/skel/Desktop that do not exist yet); we create it below. Only
# an empty argument is a usage error.
if [ -z "${DEST}" ]; then
    echo "create-shortcuts: empty destination" >&2
    exit 1
fi

mkdir -p "${DEST}"

if [ ! -d "${DEST}" ]; then
    echo "create-shortcuts: empty or missing destination: ${DEST}" >&2
    exit 1
fi

# Whether this looks like a per-user Desktop (vs. an applications/ registry dir).
desktop_dir=false
if [ "$(basename "${DEST}")" = "Desktop" ]; then
    desktop_dir=true
fi
# In an applications/ menu directory the freedesktop spec only allows Type=Application
# and Type=Service entries; Type=Link is valid inside Desktop directories only. When
# writing link-style entries to an applications/ dir we emit a Type=Application that
# launches the URL via xdg-open instead, so the entry is still valid there.
applications_dir=false
if [ "$(basename "${DEST}")" = "applications" ]; then
    applications_dir=true
fi

# Substitutes ${API_KEY_FILE} with its literal path so the .desktop entry is a
# valid, self-contained URL (freedesktop files do not do shell expansion).
render() {
    printf '%s\n' "${1}" | sed "s|\${API_KEY_FILE}|${API_KEY_FILE}|g"
}

# render_launcher <url> <name> <icon> <comment> <categories>
# Emits a native Type=Link entry for Desktop dirs, or a Type=Application wrapper
# that opens the URL via xdg-open for applications/ menu dirs (the only valid form).
render_launcher() {
    local url="$1" name="$2" icon="$3" comment="$4" categories="$5"
    if [ "${applications_dir}" = true ]; then
        printf '[Desktop Entry]\n'
        printf 'Type=Application\n'
        printf 'Exec=xdg-open %s\n' "${url}"
        printf 'Name=%s\n' "${name}"
        printf 'Comment=%s\n' "${comment}"
        printf 'Icon=%s\n' "${icon}"
        printf 'Terminal=false\n'
        printf 'Categories=%s\n' "${categories}"
    else
        printf '[Desktop Entry]\n'
        printf 'Type=Link\n'
        printf 'URL=%s\n' "${url}"
        printf 'Name=%s\n' "${name}"
        printf 'Comment=%s\n' "${comment}"
        printf 'Icon=%s\n' "${icon}"
        printf 'Terminal=false\n'
        printf 'Categories=%s\n' "${categories}"
    fi
}

# write_desktop <file> <executable?> <contents-string>
write_desktop() {
    local file="$1" exec_mode="$2" contents="$3"
    # These are generated artifacts: always (re)write them so every run
    # converges on the canonical contents and mode bits.
    render "${contents}" > "${file}"
    if [ "${exec_mode}" = "yes" ]; then
        chmod 0755 "${file}"
    fi
}

API_KEY_FILE="/etc/llama-cpp/apikey"

# Determine exec mode once: Desktop directories need +x, applications/ dirs don't
if [ ${desktop_dir} = true ]; then
    EXEC_MODE="yes"
else
    EXEC_MODE="no"
fi

# llama.cpp web UI (mirrors the pre-existing root/etc/skel/Desktop entry).
write_desktop "${DEST}/llama-cpp-webui.desktop" "${EXEC_MODE}" "$(render_launcher "http://127.0.0.1:9931" "Llamora Web UI" "web-browser" "Open the local llama.cpp inference server web UI" "Network;WebBrowser;")"

# pi (the coding agent) and its modes, combined into a single .desktop file.
# The default Exec runs plain pi; the read-only and admin variants are exposed
# as Desktop Actions, which KDE launchers offer as a menu and the application
# menu shows as a submenu (per the freedesktop Desktop Entry spec).
IFS= read -r -d '' PI_READONLY_EXEC <<'EOF' || true
sh -c 'mkdir -p "$HOME/.pi" && install -d -m 700 "$HOME/.ssh" "$HOME/.gnupg" && exec bwrap --ro-bind / / --bind "$HOME/.pi" "$HOME/.pi" --tmpfs "$HOME/.ssh" --tmpfs "$HOME/.gnupg" --dev /dev --proc /proc --tmpfs /tmp --unshare-pid --die-with-parent pi --exclude-tools write,edit'
EOF
PI_READONLY_EXEC="${PI_READONLY_EXEC%$'\n'}"

IFS= read -r -d '' PI_SUDO_READONLY_EXEC <<'EOF' || true
sudo sh -c 'mkdir -p "/root/.pi" && exec bwrap --ro-bind / / --bind "/root/.pi" "/root/.pi" --dev /dev --proc /proc --tmpfs /tmp --unshare-pid --die-with-parent pi --exclude-tools write,edit'
EOF
PI_SUDO_READONLY_EXEC="${PI_SUDO_READONLY_EXEC%$'\n'}"

write_desktop "${DEST}/pi.desktop" "${EXEC_MODE}" "[Desktop Entry]
Type=Application
Name=pi
Comment=Run the pi coding agent
Icon=utilities-terminal
Exec=pi
Terminal=true
Categories=Development;Utility;
Actions=read-only;sudo;sudo-read-only;

[Desktop Action read-only]
Name=pi (Read-Only)
Icon=utilities-terminal
Exec=${PI_READONLY_EXEC}

[Desktop Action sudo]
Name=Run pi As Admin
Icon=utilities-terminal
Exec=sudo pi

[Desktop Action sudo-read-only]
Name=pi (Admin Read-Only)
Icon=utilities-terminal
Exec=${PI_SUDO_READONLY_EXEC}"

# Remove the pre-consolidation separate mode launchers so upgrades do not leave
# duplicates next to the combined pi.desktop. These files were only ever written
# by this script, so removing them is safe.
for legacy in pi-readonly sudo-pi pi-sudo-readonly; do
    if [ -e "${DEST}/${legacy}.desktop" ]; then
        rm -f "${DEST}/${legacy}.desktop"
        echo "create-shortcuts: removed legacy ${legacy}.desktop (merged into pi.desktop)." >&2
    fi
done

# The API key text file (opens /etc/llama-cpp/apikey in the file manager).
write_desktop "${DEST}/llama-cpp-apikey.desktop" "${EXEC_MODE}" "$(render_launcher "file://${API_KEY_FILE}" "LLM API Key" "text-plain" "Open the local llama.cpp inference server API key file" "Utility;")"

# Follow the systemd logs for the llama.cpp inference server. Logs live on the
# systemd journal and are only readable with sudo, so launch journalctl -f to follow
# the unit live; Ctrl-C simply closes the terminal.
write_desktop "${DEST}/watch-llama-server.logs.desktop" "${EXEC_MODE}" '[Desktop Entry]
Type=Application
Name=llama-server Logs
Comment=Follow the systemd logs for the llama.cpp inference server
Icon=utilities-terminal
Exec=journalctl -n 1000 -f -u llama-server.service
Terminal=true
TerminalOptions=\s--noclose
Categories=System;Utility;'

# Show the RPM changelog for the llamora-base package (what changed in each
# release). Paged through less; Ctrl-C or q closes the terminal.
write_desktop "${DEST}/llamora-base-changelog.desktop" "${EXEC_MODE}" '[Desktop Entry]
Type=Application
Name=Llamora Changelog
Comment=Show the RPM changelog for the llamora-base package
Icon=text-x-generic
Exec=sh -c '"'"'rpm -q --changelog llamora-base | less'"'"'
Terminal=true
TerminalOptions=\s--noclose
Categories=System;Utility;'

# Automatic Nvidia driver installation (detects GPU and installs appropriate driver branch)
write_desktop "${DEST}/install-nvidia-drivers.desktop" "${EXEC_MODE}" '[Desktop Entry]
Type=Application
Name=Install Nvidia Drivers
Comment=Auto-detect Nvidia GPU and install the appropriate driver branch
Icon=nvidia-settings
Exec=sudo /usr/libexec/llamora/install-nvidia-drivers.sh
Terminal=true
TerminalOptions=\s--noclose
Categories=System;Settings;HardwareSettings;'

# Build llama.cpp with the CUDA backend (installs the toolkit, builds and installs
# the binaries to /usr/local, symlinking them over the llama-cpp RPM's copies).
write_desktop "${DEST}/build-llama-cpp-cuda.desktop" "${EXEC_MODE}" '[Desktop Entry]
Type=Application
Name=Build llama.cpp CUDA
Comment=Build llama.cpp with the CUDA backend and install to /usr/local
Icon=utilities-terminal
Exec=sudo /usr/libexec/llamora/build-llama-cpp-cuda.sh
Terminal=true
TerminalOptions=\s--noclose
Categories=Development;Utility;'

# Unload the LLM model to free VRAM (useful before gaming or GPU-intensive tasks)
write_desktop "${DEST}/unload-llm.desktop" "${EXEC_MODE}" '[Desktop Entry]
Type=Application
Name=Unload LLM (Free VRAM)
Comment=Unload the LLM model from memory to free up VRAM for games or other GPU applications
Icon=process-stop
Exec=python3 /usr/libexec/llamora/unload-llm.py
Terminal=true
TerminalOptions=\s--noclose
Categories=System;Utility;'

# Delete cached models no longer referenced by the active preset (default is a
# dry run; the shortcut passes --apply so the terminal shows what is deleted).
write_desktop "${DEST}/cleanup-cached-models.desktop" "${EXEC_MODE}" '[Desktop Entry]
Type=Application
Name=Clean Up Cached Models
Comment=Delete cached LLM models that are no longer in use
Icon=user-trash
Exec=python3 /usr/libexec/llamora/cleanup-models.py --apply
Terminal=true
TerminalOptions=\s--noclose
Categories=System;Utility;'

echo "create-shortcuts: wrote shortcuts to ${DEST}"
