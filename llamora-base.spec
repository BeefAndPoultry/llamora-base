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
