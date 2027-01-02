Name:           llamora-base
Version:        0.2.14
Release:        %autorelease
Summary:        Base metapackage and setup scripts for Llamora
License:        AGPL-3.0-only
URL:            https://github.com/BeefAndPoultry/llamora-base
VCS:            {{{ git_dir_vcs }}}
Source0:        {{{ git_dir_pack }}}

BuildRequires:  cmake
BuildRequires:  gcc-c++
BuildRequires:  extra-cmake-modules
BuildRequires:  appstream
BuildRequires:  qt6-qtbase-devel
BuildRequires:  cmake(Qt6Core)
BuildRequires:  cmake(Qt6Network)
BuildRequires:  cmake(KF6CoreAddons)
BuildRequires:  cmake(KF6I18n)
BuildRequires:  libksysguard-devel
BuildRequires:  lm_sensors-devel
BuildRequires:  systemd-rpm-macros

# Add any RPM dependencies you want installed and kept updated on user machines:
Requires:       cmake
Requires:       curl
Requires:       jq
Requires:       snapper
Requires:       grub-btrfs
Requires:       llama-cpp >= 1.3.0
Requires:       ksystemstats
Requires:       btrfs-assistant
Requires:       btrfsmaintenance
Requires:       pi-coding-agent
Requires:       gh
Requires:       python-huggingface-hub
Requires:       flatpak
Requires:       plasma-discover-flatpak
Requires:       podman

Requires:       linux-firmware

Requires:       mesa-vulkan-drivers
Requires:       amd-gpu-firmware
Requires:       intel-gpu-firmware
Requires:       nvidia-gpu-firmware

Requires:       atheros-firmware
Requires:       b43-fwcutter
Requires:       b43-openfwwf
Requires:       brcmfmac-firmware
Requires:       iwlegacy-firmware
Requires:       iwlwifi-dvm-firmware
Requires:       iwlwifi-mvm-firmware
Requires:       libertas-firmware
Requires:       mt7xxx-firmware
Requires:       nxpwireless-firmware
Requires:       realtek-firmware
Requires:       tiwilink-firmware
Requires:       tuned
Requires:       tuned-ppd
Requires:       thermald

Requires:       qcom-wwan-firmware
Requires:       intel-audio-firmware
Requires:       intel-vsc-firmware
Requires:       intel-lpmd
Requires:       intel-media-driver

Requires:       amd-ucode-firmware
Requires:       cirrus-audio-firmware
Requires:       dvb-firmware
Requires:       intel-npu-firmware
Requires:       iwlbluetooth-firmware
Requires:       iwlwifi-mld-firmware
Requires:       linux-firmware-whence
Requires:       liquidio-firmware
Requires:       mediatek-firmware
Requires:       mlxsw_spectrum-firmware
Requires:       mrvlprestera-firmware
Requires:       netronome-firmware
Requires:       qcom-accel-firmware
Requires:       qcom-firmware
Requires:       qed-firmware
Requires:       alsa-sof-firmware

Requires:       NetworkManager
Requires:       NetworkManager-bluetooth
Requires:       fwupd
Requires:       usb_modeswitch
Requires:       usb_modeswitch-data
Requires:       thermald

Requires:       bluedevil
Requires:       hplip
Requires:       ipp-usb
Requires:       system-config-printer-udev
Requires:       sane-backends
Requires:       sane-backends-drivers-cameras
Requires:       sane-backends-drivers-scanners

Requires:       tpm2-tools
Requires:       tpm2-tss-fapi
Requires:       udev-hid-bpf

Requires:       cups
Requires:       7zip
Requires:       dolphin-plugins
Requires:       intel-mediasdk
Requires:       intel-vpl-gpu-rt
Requires:       plasma-discover-offline-updates
Requires:       ark

Requires:       libcanberra-backend-pulse
Requires:       jack-audio-connection-kit
Requires:       colord
Requires:       colord-kde
Requires:       dragon
Requires:       elisa-player
Requires:       vlc
Requires:       kaffeine
Requires:       ImageMagick
Requires:       ffmpeg
Requires:       ffmpegthumbs
Requires:       python3-opencv
Requires:       python3-numpy
Requires:       opencv-data

# PDFs
Requires:       poppler-utils
Requires:       qpdf
Requires:       poppler-data
Requires:       ocrmypdf
Requires:       pandoc
Requires:       pandoc-pdf
Requires:       weasyprint
Requires:       tesseract
Requires:       tesseract-osd
Requires:       tesseract-langpack-eng
Requires:       python3-piper-tts
Requires:       whisper-cpp
Requires:       espeak-ng
Requires:       speech-dispatcher
Requires:       alsa-utils

# Office
Requires:       libreoffice
Requires:       libreoffice-calc
Requires:       libreoffice-writer
Requires:       libreoffice-impress
Requires:       odfpy
Requires:       python-openpyxl
Requires:       sqlite

Requires:       gwenview
Requires:       kde-gtk-config
Requires:       kdeplasma-addons
Requires:       kfind
Requires:       khelpcenter
Requires:       kde-connect
Requires:       kio-admin
Requires:       kjournald
Requires:       kolourpaint
Requires:       kwrite
Requires:       okular
Requires:       plasma-discover-notifier
Requires:       plasma-drkonqi
Requires:       plasma-print-manager
Requires:       plymouth
Requires:       samba
Requires:       samba-client
Requires:       samba-usershares
Requires:       spectacle
Requires:       systemd-oomd-defaults
Requires:       ydotool

# Fonts
Requires:       default-fonts

%description
Core dependencies, configuration files, and setup scripts for Llamora.

%prep
#%%autosetup -n %%{name}-%%{version}
#%%autosetup
# Unpacks the archive generated by git_dir_pack
# {{{ git_dir_setup_macro }}}
%setup -q -c -T
tar -xzf %{SOURCE0} --strip-components=1

%build
cd plugins/ksystemstats-llamacpp
%cmake
%cmake_build

%install
cd plugins/ksystemstats-llamacpp
%cmake_install
# Wildcard install of the whole scripts directory
install -D -m 0755 -t %{buildroot}%{_libexecdir}/llamora \
    %{_builddir}/%{name}-%{version}/scripts/*.sh
install -D -m 0755 -t %{buildroot}%{_libexecdir}/llamora \
    %{_builddir}/%{name}-%{version}/scripts/*.py
# Ensure all Python scripts have executable permissions
chmod 0755 %{buildroot}%{_libexecdir}/llamora/*.py
# License file (AGPL-3.0-only), installed to the standard licenses dir
install -D -m 0644 %{_builddir}/%{name}-%{version}/LICENSE \
    %{buildroot}%{_licensedir}/%{name}/LICENSE
install -D -m 0644 %{_builddir}/%{name}-%{version}/plugins/ksystemstats-llamacpp/llama-monitor.page \
    %{buildroot}/etc/skel/.local/share/plasma-systemmonitor/llama-monitor.page
# llama.cpp inference server + its sysconfig, installed by llamora-base
install -D -m 0644 %{_builddir}/%{name}-%{version}/services/llama-server.service \
    %{buildroot}%{_sysconfdir}/systemd/system/llama-server.service
install -D -m 0644 %{_builddir}/%{name}-%{version}/services/llama-server \
    %{buildroot}%{_sysconfdir}/sysconfig/llama-server
# pi service-menu desktop entry (adds "Open Pi Agent Here" to Dolphin), installed by llamora-base
install -D -m 0644 %{_builddir}/%{name}-%{version}/data/pi.desktop \
    %{buildroot}%{_datadir}/kio/servicemenus/pi.desktop
# Profile.d environment script for the agentic layer (installed by llamora-base)
install -D -m 0644 %{_builddir}/%{name}-%{version}/data/llamora-on-login.sh \
    %{buildroot}%{_sysconfdir}/profile.d/llamora-on-login.sh
# pi-config-sync autostart entry; runs at KDE session login (installed by llamora-base)
install -D -m 0644 %{_builddir}/%{name}-%{version}/data/pi-config-sync.desktop \
    %{buildroot}%{_sysconfdir}/xdg/autostart/pi-config-sync.desktop
# Plasma updates script that auto-injects the pi-agent widget into the bottom panel
# on every user login. Installed to the standard Plasma updates directory so
# Plasma runs it automatically; the postinstall script also ensures it is in
# place by copying from the repo (idempotent).
install -D -m 0644 %{_builddir}/%{name}-%{version}/scripts/llamora-add-pi-widget.js \
    %{buildroot}%{_datadir}/plasma/shells/org.kde.plasma.desktop/contents/updates/llamora-add-pi-widget.js
# KWin bridge script package (KWin/Script), installed by llamora-base.
# The build-root 'install' has no -r flag. Use mkdir + cp -r (which honours the
# 022 umask: dirs -> 0755, files -> 0644) so the copied tree never inherits the
# source dir's restrictive mode; no chmod needed.
mkdir -p %{buildroot}%{_datadir}/kwin-scripts
cp -r %{_builddir}/%{name}-%{version}/plugins/kwin-bridge %{buildroot}%{_datadir}/kwin-scripts/kwin-bridge
# Ship pi agent files to /etc/skel/.pi/agent/:
# - APPEND_SYSTEM.md is the packaged template pi-config-sync.py reads at runtime
#   and copies into every user's ~/.pi/agent/APPEND_SYSTEM.md.
# - skills/ are the packaged skills pi-config-sync.py copies into every user's
#   ~/.pi/agent/skills/.
# - extensions/ are the packaged pi extensions pi-config-sync.py copies into
#   every user's ~/.pi/agent/extensions/.
# They live in /etc/skel/ (not /root/) so new users get them in their home from
# day one and so a system admin's own customizations under /root are never
# propagated to regular users.
mkdir -p %{buildroot}/etc/skel/.pi/agent/skills
mkdir -p %{buildroot}/etc/skel/.pi/agent/extensions
install -D -m 0644 %{_builddir}/%{name}-%{version}/data/APPEND_SYSTEM.md \
    %{buildroot}/etc/skel/.pi/agent/APPEND_SYSTEM.md
cp -r %{_builddir}/%{name}-%{version}/skills/* %{buildroot}/etc/skel/.pi/agent/skills/
cp -r %{_builddir}/%{name}-%{version}/extensions/* %{buildroot}/etc/skel/.pi/agent/extensions/

# Ship the hardware-detection override under both names:
# - models-override.conf is the LIVE file, marked %config(noreplace) in %files
#   so an upgrade never clobbers a user's hand-tuned version (an unmodified
#   file is updated to the new default; a modified one is kept, with the new
#   default saved alongside as .rpmnew).
# - models-override.default.conf is an always-updated template; llamora-
#   postinstall.sh seeds the live file from it only when the live file is
#   missing (e.g. the user deleted it).
mkdir -p %{buildroot}%{_sysconfdir}/llamora
install -D -m 0644 %{_builddir}/%{name}-%{version}/data/models-override.conf \
    %{buildroot}%{_sysconfdir}/llamora/models-override.conf
install -D -m 0644 %{_builddir}/%{name}-%{version}/data/models-override.conf \
    %{buildroot}%{_sysconfdir}/llamora/models-override.default.conf

%post
# Runs automatically when the RPM is installed or upgraded via dnf5.
# Delegates to llamora-postinstall.sh which handles first-install vs. update
# dispatch and common tasks (API key generation, pi-config-sync) on every run.
if ! %{_libexecdir}/llamora/llamora-postinstall.sh; then
    status=$?
    echo "llamora-base: postinstall script failed with status ${status}" >&2
    exit "$status"
fi

%posttrans
# TODO: can't run dnf here, but if we have cross-dep stuff it can go here

%files
%license %{_licensedir}/%{name}/LICENSE
%dir %{_libexecdir}/llamora
%{_libexecdir}/llamora/*.sh
%{_libexecdir}/llamora/*.py
%{_libdir}/qt6/plugins/ksystemstats/ksystemstats_plugin_llamacpp.so
%{_libdir}/qt6/plugins/ksystemstats/metadata.json
/etc/skel/.local/share/plasma-systemmonitor/llama-monitor.page
%{_sysconfdir}/systemd/system/llama-server.service
%{_sysconfdir}/sysconfig/llama-server
%{_datadir}/kio/servicemenus/pi.desktop
%{_sysconfdir}/profile.d/llamora-on-login.sh
%{_sysconfdir}/xdg/autostart/pi-config-sync.desktop
%{_datadir}/plasma/shells/org.kde.plasma.desktop/contents/updates/llamora-add-pi-widget.js
%{_datadir}/kwin-scripts/kwin-bridge/README.md
%{_datadir}/kwin-scripts/kwin-bridge/metadata.json
%{_datadir}/kwin-scripts/kwin-bridge/contents/code/main.js
%config(noreplace) %{_sysconfdir}/llamora/models-override.conf
%{_sysconfdir}/llamora/models-override.default.conf
/etc/skel/.pi/agent/APPEND_SYSTEM.md
/etc/skel/.pi/agent/skills/
/etc/skel/.pi/agent/extensions/

%changelog
* Fri Jan 01 2027 - 0.2.14
- Tweaking Intel iGPU stuff

* Fri Jan 01 2027 - 0.2.13
- Fixes for llama.cpp crashes on Intel UHD

* Thu Dec 31 2026 - 0.2.12
- Smarter VRAM detection and MoE cache sizing

* Thu Dec 31 2026 - 0.2.11
- Tweaked some branding stuff

* Wed Dec 30 2026 - 0.2.10
- New llamora-notify pi extension: desktop notification + terminal
  progress bar (ConEmu OSC 9;4) when the agent settles; per-user config
  at ~/.pi/agent/llamora-notify.json. Packaged and auto-synced to every
  user by pi-config-sync
- Improvements to llamora-delegate pi extension
- New opencv-video-scan skill (fast CPU frame scanning with OpenCV);
  add python3-opencv, python3-numpy, opencv-data Requires
- Add kde-connect and ydotool Requires
- llamora-postinstall: flip ShowInHistory to true for the
  [Applications][@other] section of /etc/xdg/plasmanotifyrc so
  notifications from applications without their own configuration
  appear in the notification history by default
- pi-config-sync: merge the existing settings.json under the generated
  config instead of overwriting it, so keys pi maintains at runtime
  (e.g. lastChangelogVersion) survive an update
- ksystemstats-llamacpp: query /slots and /metrics with autoload=false
  so polling never triggers --models-autoload for an unloaded GGUF

* Mon Dec 28 2026 - 0.2.9
- Combine the pi agent launch modes into a single pi.desktop using
  Desktop Actions (read-only, sudo, sudo-read-only)
- pi-config-sync: remove the legacy delegate.ts / delegate/ extension
  artifacts older versions left in ~/.pi/agent/extensions (the extension
  is now llamora-delegate)

* Sun Dec 27 2026 - 0.2.8
- Improvements to delegate extension for pi
- pi commands for delegate

* Thu Dec 24 2026 - 0.2.7
- Move the generated models.ini to /var/lib/llamora/models.ini,
  a plain root-owned world-readable location
- Rename the profile.d environment script to llamora-on-login.sh
  (agentic.sh -> /etc/profile.d/llamora-on-login.sh)
- Clean Up Cached Models shortcut to free up disk space

* Wed Dec 23 2026 - 0.2.6
- Package the delegate pi extension
- APPEND_SYSTEM.md: podman sandboxing guidance
- office-docs skill: import-sheet improvements

* Tue Dec 22 2026 - 0.2.5
- Fixed dependencies

* Tue Dec 22 2026 - 0.2.4
- Office document and spreadsheet handling

* Mon Dec 21 2026 - 0.2.3
- Enable btrfs quotas (qgroups) and rescan on first install

* Fri Dec 18 2026 - 0.2.2
- Better auto install of Nvidia drivers
- Tweak Qwen 4 configs

* Thu Dec 17 2026 - 0.2.1
- Default skills and prompts

* Fri Dec 11 2026 - 0.2.0
- Default pi extensions: pi-tuck, pi-caffeinate, and pi-selfskills
- Default APPEND_SYSTEM.md prompt
- Add KDE AI Chat widget

* Fri Dec 11 2026 - 0.1.15
- Fixed pi config sync script

* Fri Dec 11 2026 - 0.1.14
- Update desktop shortcuts: add Build llama.cpp (CUDA) entry and point the Nvidia
  driver install shortcuts at the new install-rtx-drivers.sh / install-gtx-drivers.sh
  scripts
- Ship install-rtx-drivers.sh (RTX / GTX 16XX series) and install-gtx-drivers.sh
  (older GTX 9XX/10XX 580xx) as /usr/libexec/llamora helpers
- Fix LLM Unload shortcuts
- Tweak pi settings

* Thu Dec 10 2026 - 0.1.13
- Fixed chattr
- Tweaked zswap sizing

* Wed Dec 09 2026 - 0.1.12
- Tweak pi default settings
- Disable compression and CoW for models cache

* Tue Dec 08 2026 - 0.1.11
- pi settings fix images and default tools
- Custom models.ini files

* Fri Dec 04 2026 - 0.1.10
- Ship hardware-detection overrides as models-override.default.conf instead of
  models-override.conf so upgrades never clobber a user's live config; the
  live file is now seeded from the default only when it is missing.
- Keep models-override.conf owned as %config(noreplace) so upgrades preserve a
  user's hand-tuned live config instead of rpm deleting the unowned file.
- Added Qwen 4 35b

* Fri Dec 04 2026 - 0.1.9
- Debug zswap setup

* Fri Dec 04 2026 - 0.1.8
- Debug zswap setup

* Fri Dec 04 2026 - 0.1.7
- Debug zswap setup

* Fri Dec 04 2026 - 0.1.6
- Fixes for install in CHROOT

* Fri Dec 04 2026 - 0.1.5
- Move enable_llama_server from llamora-firstinstall.sh to llamora-postinstall.sh
  and make it idempotent (enable if absent, restart if present)
- Store the package version in the initialization marker (/var/lib/llamora/.initialized)
  and update it on each successful install/upgrade
- Reduce llamora-update.sh to a placeholder; its work now lives in llamora-postinstall.sh
- Switch model selection from free space to total disk size in llama-cpp-populate-models.py
  (rename the models-override key free_space_gb to disk_gb and raise min_space thresholds
  accordingly); update models-override.conf documentation
- Only sync pi agent configs for real user accounts in pi-config-sync.py (skip /home
  dotdirs like .snapshots and directories without a passwd account)
- Fix generate_key.py shebang placement and add a header comment
- Bump version to 0.1.5

* Fri Dec 04 2026 - 0.1.4
- Rename llamora-firstboot.sh to llamora-firstinstall.sh for clarity
- Create llamora-postinstall.sh as the main %post entry point
- Move API key generation and pi-config-sync to run on every install/update
- Simplify %post to delegate to llamora-postinstall.sh
- Update llamora-update.sh to remove redundant pi-config-sync (now in postinstall)
- Add systemctl daemon-reload to llamora-update.sh before restarting llama-server
- Update AGENTS.md to document the new script structure

* Fri Dec 04 2026 - 0.1.3
- Add /etc/llamora/models-override.conf to override hardware detection values
  (mem_gb, vram_gb, free_space_gb) and to disable overwriting models.ini
- Add MiniCPM5-15B model tier to llama-cpp-populate-models.py
- Use eglinfo "Total available memory" with a conservative heuristic for
  unified-memory VRAM detection instead of the fluctuating renderbuffer line
- Ensure installed *.py scripts keep their executable permissions

* Thu Dec 03 2026 - 0.1.2
- Fix snapper setup

* Thu Dec 03 2026 - 0.1.1
- Add per-release update hook (llamora-update.sh) executed on install/upgrade
- Add the pi service-menu desktop entry (Open Pi Agent Here in Dolphin) from the llamora repo
- Add the agentic profile.d environment, pi-config-sync autostart entry and the KWin bridge script package from the llamora repo
- Fix the pi-config-sync autostart Exec path to the installed /usr/libexec/llamora location
- Bump version to 0.1.1
- Build and package the ksystemstats llama.cpp plugin from source
- Leave firstboot initialization unmarked when setup fails
- Fix the firstboot source path and package file manifest
- Install the plugin beside its metadata using modern KDE install directories
- Ship llama.cpp inference server (llama-server.service + sysconfig) and its helper scripts from llamora-base, and init them in llamora-firstboot.sh

* Tue Dec 01 2026 - 0.1.0-1
- Initial release with core dependencies and first-time setup script
