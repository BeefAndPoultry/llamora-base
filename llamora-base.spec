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
Requires:       pi-coding-agent

Requires:       linux-firmware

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

Requires:       NetworkManager
Requires:       NetworkManager-bluetooth
Requires:       fwupd
Requires:       usb_modeswitch
Requires:       usb_modeswitch-data
Requires:       thermald

Requires:       hplip
Requires:       system-config-printer-udev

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
