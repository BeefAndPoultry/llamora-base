Name:           llamora-base
Version:        0.1.0
Release:        1%{?dist}
Summary:        Base metapackage and setup scripts for Llamora
License:        MIT
URL:            https://github.com/BeefAndPoultry/llamora-base

BuildArch:      noarch

# Add any RPM dependencies you want installed and kept updated on user machines:
Requires:       curl
Requires:       jq
Requires:       snapper
Requires:       grub-btrfs
Requires:       llama-cpp
Requires:       btrfs-assistant
Requires:       btrfsmaintenance
Requires:       pi-coding-agent
Requires:       flatpak
Requires:       plasma-discover-flatpak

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

Requires:       jack-audio-connection-kit
Requires:       colord
Requires:       colord-kde
Requires:       dragon
Requires:       elisa-player
Requires:       vlc
Requires:       kaffeine
Requires:       ffmpegthumbs
Requires:       gwenview
Requires:       hplip
Requires:       kde-gtk-config
Requires:       kdeplasma-addons
Requires:       kfind
Requires:       khelpcenter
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
Requires:       system-config-printer-udev
Requires:       systemd-oomd-defaults

# Fonts
Requires:       default-fonts

%description
Core dependencies, configuration files, and setup scripts for Llamora.

%prep
# Nothing to unpack when building directly from your Git repo via rpkg

%build
# Pure scripts/configs; no compilation needed

%install
#install -D -m 0755 %{_sourcedir}/scripts/llamora-firstboot.sh \
#    %{buildroot}%{_libexecdir}/llamora/llamora-firstboot.sh

%post
# Runs automatically when the RPM is installed or upgraded via dnf5
# Guard it so first-time setup only runs once even across future RPM updates:
#if [ ! -f /var/lib/llamora/.initialized ]; then
#    mkdir -p /var/lib/llamora
#    %{_libexecdir}/llamora/llamora-firstboot.sh || :
#    touch /var/lib/llamora/.initialized
#fi

%files
#%dir %{_libexecdir}/llamora
#%{_libexecdir}/llamora/llamora-firstboot.sh

%changelog
* Tue Dec 01 2026 - 0.1.0-1
- Initial release with core dependencies and first-time setup script
