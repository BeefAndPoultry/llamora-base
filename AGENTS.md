# AGENTS.md — llamora-base

Guidance for contributors and AI agents working in this repository. It describes
what this package is, how it is built and installed, and what it configures at
first boot and on upgrades. The authoritative source of truth is the code in
this repo — if you spot drift between this file and the actual files here,
trust the **code** and update this file.

## What this project is

`llamora-base` is the **RPM metapackage + runtime stack** for
[Llamora](https://github.com/BeefAndPoultry/llamora) (a KIWI NG-built Fedora
live ISO). The Llamora ISO ships a *dummy* `llamora-base` RPM (version 0.0.1,
no files, no scripts — built from `dummy.spec` in the llamora repo) purely so
the first `dnf upgrade` replaces it with the **real** RPM from the Copr repo
`beefandpoultry/llamora-base`. This repo produces that real RPM.

As of version 0.1.1, everything that used to live in the llamora repo's `root/`
overlay was moved here and is now packaged by this RPM:

- the `llama-server` systemd unit and its sysconfig,
- the launcher, model-populate, pi-config-sync and API-key scripts,
- the `ksystemstats` native sensor plugin for plasma-systemmonitor,
- the KWin MCP bridge script (`kwin-bridge`, issue #49),
- desktop/service-menu entries and the profile.d environment.

The package is a **metapackage in the strict sense**: it pulls in a large list
of `Requires` (GPU/wireless firmware, printing, media apps, `llama-cpp`,
`pi-coding-agent`, `ksystemstats`, `snapper`, …) so an installed Llamora system
gets the complete desktop, while the ISO itself stays small.

## Repository structure

```text
├── llamora-base.spec          # The RPM spec (name, Requires, %install, %post, %files)
├── data/                      # Static files installed by the RPM
│   ├── agentic.sh             # -> /etc/profile.d/agentic.sh (LLAMA_BASE_URL, LLAMA_API_KEY, ctx size)
│   ├── pi.desktop             # -> /usr/share/kio/servicemenus/pi.desktop ("Open Pi Agent Here")
│   ├── pi-config-sync.desktop # -> /etc/xdg/autostart/pi-config-sync.desktop (per-login re-sync)
│   └── models-override.conf   # -> /etc/llamora/models-override.conf (%config(noreplace), the live
                                #    file) AND /etc/llamora/models-override.default.conf (template
                                #    used to seed the live file only if it is missing)
├── scripts/                   # Installed to /usr/libexec/llamora/ (all 0755)
│   ├── llamora-postinstall.sh # Post-install/update orchestrator (calls firstinstall or update)
│   ├── llamora-firstinstall.sh # One-time setup (snapper, zswap, shortcuts)
│   ├── llamora-update.sh      # Per-upgrade hook (restart server, re-sync pi configs)
│   ├── llama-cpp-launcher.sh  # exec llama-server with models preset + optional API key
│   ├── llama-cpp-populate-models.py  # RAM/VRAM tier detection -> models.ini
│   ├── pi-config-sync.py      # Writes ~/.pi/agent/{auth,models,settings}.json
│   ├── generate_key.py        # 8-word API key generator (secrets.SystemRandom)
│   ├── create-shortcuts.sh    # Writes the 7 desktop shortcuts (idempotent, never clobbers)
│   ├── install-zswap.sh       # zswap + btrfs swapfile setup
│   └── install-kwin-bridge.sh # Opt-in kwin-bridge installer
├── services/
│   ├── llama-server.service   # -> /etc/systemd/system/llama-server.service
│   └── llama-server           # -> /etc/sysconfig/llama-server (LLAMA_HOST/PORT/PRESET/ARGS)
├── plugins/
│   ├── ksystemstats-llamacpp/ # C++/Qt6/KF6 ksystemstats plugin (+ its own AGENTS.md)
│   └── kwin-bridge/           # KWin/Script package (issue #49, Phase 1 — KWin side only)
└── .github/workflows/
    └── copr.yml               # CI: builds the full RPM via build-and-install.sh; submits to
                                #    Copr only when the COPR_CONFIG secret is set
```

## How the RPM is built and installed

### Spec highlights (`llamora-base.spec`)

- `Version: 0.1.10`, `License: MIT`, sources come from the git_dir macros
  (`git_dir_vcs` / `git_dir_pack`), unpacked with a plain `tar` in `%prep`.
- `%build`/`%install` build the `ksystemstats-llamacpp` plugin with CMake
  (`kcoreaddons_add_plugin` via `CMakeLists.txt`) and install it to
  `/usr/lib64/qt6/plugins/ksystemstats/ksystemstats_plugin_llamacpp.so`
  (+ `metadata.json`).
- All `scripts/*.sh` and `scripts/*.py` are installed to
  `/usr/libexec/llamora/` with mode `0755` (Python scripts get an explicit
  `chmod 0755`).
- `llama-monitor.page` (a plasma-systemmonitor skeleton page) is installed to
  `/etc/skel/.local/share/plasma-systemmonitor/` so every user gets it.
- `kwin-bridge` is copied with `mkdir` + `cp -r` (no `-r` on `install`) into
  `/usr/share/kwin-scripts/kwin-bridge/`.
- `data/models-override.conf` is installed under **two** names: the live
  `/etc/llamora/models-override.conf`, owned as `%config(noreplace)` so an
  upgrade never clobbers a user's hand-tuned file, and
  `/etc/llamora/models-override.default.conf`, an always-updated template.
- `%files` lists the plugin `.so` and metadata, the libexec scripts, the
  service/sysconfig files, the desktop entries, and the kwin-bridge files
  **individually** — if you add a file under `plugins/kwin-bridge/`, remember
  to add it to `%files` as well.
### `%post` — install/update orchestration

The spec's `%post` delegates to `llamora-postinstall.sh`, which handles the
dispatch logic and common tasks on every install/update:

```bash
if ! %{_libexecdir}/llamora/llamora-postinstall.sh; then
    status=$?
    echo "llamora-base: postinstall script failed with status ${status}" >&2
    exit "$status"
fi
```

`llamora-postinstall.sh` performs (in order):
1. **Ensure API key** (every install/update): generates it if missing.
2. **Seed models-override.conf** (every install/update): copies
   `/etc/llamora/models-override.default.conf` to the live `models-override.conf`
   only when the live file is missing. On a normal upgrade the live file is
   already owned by the RPM as `%config(noreplace)`, so this is a no-op; it
   only matters when the live file was deleted. A user's hand-tuned file is
   preserved across upgrades either way (the shipped `.default` is always
   overwritten).
3. **Dispatch**: checks `/var/lib/llamora/.initialized` marker:
   - **First install**: runs `llamora-firstinstall.sh`, then writes the marker.
   - **Subsequent installs**: runs `llamora-update.sh`.
4. **Sync pi configs** (every install/update): runs `pi-config-sync.py` **after** dispatch so `models.ini` is up-to-date (updated by `llama-server.service` on first install or restart on update).

A failing first-install does **not** write the marker, so setup is retried on a
later package install; a failing update hook fails the transaction.

### First install — `llamora-firstinstall.sh`

Run once by `llamora-postinstall.sh` on first install (which itself runs when
the dummy RPM is replaced during the first `dnf upgrade` — triggered by the
anaconda post-install or by `agentic-firstboot.service` on an installed system,
see the llamora repo's `AGENTS.md`). It performs, in order:

1. **snapper** — creates btrfs root/home configs, enables their timers,
   enables `grub-btrfsd`, takes a baseline snapshot.
2. **zswap** — via `install-zswap.sh` (runtime sysfs + GRUB persistence +
   btrfs swapfile in `/swap`, sized min(free/10, 24 GB, RAM size); disables zram).
3. **llama-server** — `systemctl enable --now llama-server.service`, guarded by
   `rpm -q llama-cpp` so a minimal install without llama.cpp still succeeds.
4. **desktop shortcuts** — runs `create-shortcuts.sh` (system-wide copies plus
   per-user copies chowned to each user). Never clobbers existing files.

**Note:** API key generation and pi-config-sync are now handled by
`llamora-postinstall.sh` on every install/update, not just first install.

### Upgrades — `llamora-update.sh`

Runs on every package install/upgrade after first boot (dispatched by
`llamora-postinstall.sh`). Best-effort by design: runs `systemctl daemon-reload`
and restarts `llama-server.service` (so unit file and config changes take effect);
skips silently when the service is absent and never fails the update.

**Note:** pi-config-sync is now handled by `llamora-postinstall.sh` on every
install/update, not just in the update hook.

## Building the RPM locally

The spec is written for the Copr build system and relies on `%autorelease` plus
`{{{ git_dir_pack }}}`/`{{{ git_dir_vcs }}}` placeholders that stock rpmbuild
won't expand, and `%setup`'s `--strip-components=1` expects a tarball with a
single top-level dir of the version name. `build-and-install.sh` (repo root,
mode 0755) handles all of it end-to-end: it installs the deps, reads the
`Version:` from the spec, archives the **working tree** (tracked *and*
untracked files — git is not required) with a single `llamora-base-<version>/`
prefix straight into `SOURCES/` (minus `.git` metadata and local build
artifacts), stages the spec (injecting the placeholders in
a build copy only — the committed spec stays untouched so the Copr path keeps
working), builds, and installs with `rpm --nosignature` (so the missing GPG
signature doesn't abort the transaction before `%post` runs), then runs the
`%post` install/update orchestration.

```bash
./build-and-install.sh             # build + install (needs root)
./build-and-install.sh --no-install   # build only
./build-and-install.sh --no-deps      # skip dependency installation
```

`RPMBUILD_ROOT` overrides the rpmbuild layout (default `/tmp/rpmbuild`; note
stock rpmbuild's `_topdir` defaults to `$HOME/rpmbuild`, so the script passes
`--define "_topdir ${RPMBUILD_ROOT}"` explicitly). Because it archives the
working tree (untracked files included), uncommitted local edits build without
needing a commit or `git add`. The two
things still worth remembering by hand:

- **Never commit a spec edit that hardcodes `Source0`.** The tarball path is
  injected in a build copy only — committing it would break Copr's
  `{{{ git_dir_pack }}}` substitution.
- **The tarball needs a leading dir.** With no leading directory, `--strip
  components=1` strips the *real* top-level dirs (`data/`, `scripts/`,
  `plugins/`, …), flattening the tree. The script always uses the single
  `llamora-base-<version>/` prefix (what `git_dir_pack` produces for Copr).

## The runtime stack in detail

### systemd service — `llama-server`

`services/llama-server.service` (installed to `/etc/systemd/system/`):

- `DynamicUser=yes`, `StateDirectory=llama-cpp`, `CacheDirectory=llama-server`
  (with `XDG_CACHE_HOME`), `ConfigurationDirectory=llama-cpp`,
  `SupplementaryGroups=render video`, `PrivateDevices=no`.
- `Nice=19` so the server never starves the desktop.
- `After/Wants=network-online.target systemd-udev-settle.service
  nvidia-persistenced.service`; `ConditionFileIsExecutable=/usr/bin/llama-server`.
- `ExecStartPre=+/usr/bin/python3 /usr/libexec/llamora/llama-cpp-populate-models.py`
  — runs as **root** (`+`): regenerates `models.ini` and clears the btrfs
  copy-on-write/compression flags on the model cache dir (see Model selection).
- `ExecStartPre=+/usr/libexec/llamora/pi-config-sync.py` — runs as **root**
  (`+`) to sync `/root/.pi/agent/` from the fresh models.ini.
- `ExecStart=/usr/libexec/llamora/llama-cpp-launcher.sh`, `Restart=on-failure`.

`services/llama-server` (installed to `/etc/sysconfig/llama-server`):

```ini
LLAMA_HOST="127.0.0.1"
LLAMA_PORT="9931"
LLAMA_PRESET="/var/lib/llama-cpp/models.ini"
LLAMA_ARGS="--metrics --slots --models-max 1"
```

`--metrics`/`--slots` expose Prometheus telemetry and the slots API on
loopback, gated behind the same API key as inference — used by the
ksystemstats plugin (issue #41) and plasma-systemmonitor.

### Launcher — `llama-cpp-launcher.sh`

- Refuses to start if `/var/lib/llama-cpp/models.ini` is missing or empty.
- Ensures `LLAMA_CACHE` exists when set.
- Appends `--api-key-file /etc/llama-cpp/apikey` when the key file exists
  (skipped when absent so the service still starts without a key).
- `exec`s `/usr/bin/llama-server --models-preset $LLAMA_PRESET --host
  $LLAMA_HOST --port $LLAMA_PORT $LLAMA_ARGS` (host defaults to `127.0.0.1`,
  port to `9931`).

### Model selection — `llama-cpp-populate-models.py`

- Detects RAM (`/proc/meminfo`), free space, and VRAM (`eglinfo` "Total
  available memory" heuristic, `nvidia-smi`, sysfs) to pick a **model tier**
  from a registry (e.g. tiel-35b IQ4_XS/IQ3_XXS, MiniCPM5-15B, lfm3-1.7b).
- Writes `/var/lib/llama-cpp/models.ini` (the preset llama-server loads);
  skips the write when the chosen tier is already cached or space is short.
- Best-effort `chattr +C -c` on the model cache dir (`/var/cache/private/llama-server`)
  on every run: on btrfs the NoCoW flag is inherited by newly downloaded model
  GGUFs and disables compression, keeping them off the copy-on-write path.
  Needs root (the `+` on the unit's `ExecStartPre`); silently skips on
  non-btrfs or when `chattr` is missing.
- Honours `/etc/llamora/models-override.conf` (`mem_gb`, `vram_gb`,
  `disk_gb`, `write=false` to protect a hand-tuned models.ini).
  Command-line flags (`--mem-gb` etc.) still take precedence when run
  manually.

### pi agent configuration — `pi-config-sync.py`

Writes three files per user home (`$HOME`, or every existing home when run as
root — it chowns the result to the home owner):

- `~/.pi/agent/auth.json` — API key (`/etc/llama-cpp/apikey`) + base URL from
  `LLAMA_HOST`/`LLAMA_PORT` in `/etc/sysconfig/llama-server`.
- `~/.pi/agent/models.json` — provider/model catalog from the active preset in
  `/var/lib/llama-cpp/models.ini` (model id + context window).
- `~/.pi/agent/settings.json` — default provider/model/thinking level.

When it runs:

- `llama-server.service` `ExecStartPre=+` (as root) on every service start.
- Every package install/update via `llamora-postinstall.sh`.
- Every KDE login via the autostart entry
  `/etc/xdg/autostart/pi-config-sync.desktop`
  (`Exec=/usr/bin/python3 /usr/libexec/llamora/pi-config-sync.py`,
  `OnlyShowIn=KDE;`, `NoDisplay=true`).

Missing source files degrade to safe defaults so it never blocks startup.

### API key

- Generated by `generate_key.py` (8-word key, `secrets.SystemRandom`) on every
  package install/update via `llamora-postinstall.sh` → `/etc/llama-cpp/apikey`
  (mode `0644`). The key is only generated if it doesn't already exist.
- World-readable is intentional: the server listens on `127.0.0.1` only.
- Rotate with:
  `/usr/libexec/llamora/generate_key.py > /etc/llama-cpp/apikey && chmod 644 /etc/llama-cpp/apikey`
  (then `systemctl restart llama-server` and `pi-config-sync.py` to propagate).
- Clients authenticate with `Authorization: Bearer $(cat /etc/llama-cpp/apikey)`.

### Desktop shortcuts — `create-shortcuts.sh`

Writes 7 entries, never clobbering existing files: the web UI link
(`http://127.0.0.1:9931`), pi, pi-readonly (bwrap sandbox), sudo-pi,
pi-sudo-readonly, an apikey file link, and a journalctl -f service watcher.
`Type=Link` entries for Desktop dirs; `Type=Application` (xdg-open wrapper)
for applications dirs.

### Environment — `data/agentic.sh`

Installed to `/etc/profile.d/agentic.sh`; exports `LLAMA_BASE_URL` (from
sysconfig), `LLAMA_API_KEY` (from `/etc/llama-cpp/apikey`) and
`LLAMA_MAX_CTX_SIZE` (from the active preset in models.ini) so any shell or
OpenAI-compatible client can reach the server without reading pi's per-user
config. Degrades to safe defaults when files are missing.

### ksystemstats plugin — `plugins/ksystemstats-llamacpp/`

A C++/Qt6/KF6 plugin exposing llama.cpp's `/models`, `/slots` and `/metrics`
as **native sensors** in plasma-systemmonitor (issue #41). It resolves the
currently `loaded` model via `/models` first, then queries `/slots` and
`/metrics` with `?model=<id>` so it never triggers `--models-autoload` on a
second GGUF. Built by this RPM's `%build`/`%install` (CMake,
`kcoreaddons_add_plugin`); see its own [`AGENTS.md`](plugins/ksystemstats-llamacpp/AGENTS.md)
and `README.md` for details. The `llama-monitor.page` skeleton page is shipped
for users to copy into their own systemmonitor layout.

### KWin bridge — `plugins/kwin-bridge/`

The installable KWin/Script half of the KWin MCP Server (issue #49, Phase 1 —
KWin side only). Serialises window state via KWin's `workspace` API and polls
the D-Bus service `org.fedora.Agentic.KWin` for queued window actions; every
D-Bus call is wrapped in `try/catch` so the bridge is inert until the Rust
daemon half exists. Installed to `/usr/share/kwin-scripts/kwin-bridge/` but
**opt-in only** — users enable it with
`/usr/libexec/llamora/install-kwin-bridge.sh` (degrades gracefully when KDE
tooling is missing). The Rust daemon, its RPM/systemd packaging, and the
polling-vs-event-driven decision remain open per issue #49.

## CI — `.github/workflows/copr.yml`

Triggers: pushes to `main` and `v*` tags. In a `fedora:45` container it
installs the build deps, then builds the full RPM via
`build-and-install.sh --no-deps --no-install` (build-only: `rpm -ivh`'s `%post`
is host-specific — snapper/zswap/systemctl — and fails inside the container),
uploads the RPM + SRPM as artifacts, and submits to Copr.

The Copr submit step runs only when the `COPR_CONFIG` secret is set; until it
is linked the step is skipped (see the workflow).

## Conventions and gotchas

- **Version bumps**: update `Version:` in the spec **and** add a `%changelog`
  entry (the changelog is the de-facto history of what moved where).
- **`%files` is explicit**: new scripts under `scripts/` are covered by the
  `*.sh`/`*.py` globs, but anything new under `plugins/kwin-bridge/` or a new
  `data/` file must be added to `%files` (and usually to `%install`).
- **Building locally**: the spec is written for Copr (`%autorelease` + Copr
  placeholders). Build+install with `./build-and-install.sh` — it handles the
  deps, the `llamora-base-<version>/` tarball prefix and placeholder injection
  (see *Building the RPM locally* above). Do **not** commit a spec edit that
  hardcodes `Source0`.
- **Scripts are installed 0755**: keep shebangs correct; Python scripts must
  stay executable (the spec chmods them explicitly).
- **Paths**: runtime scripts live under `/usr/libexec/llamora/`, config under
  `/etc/llamora/`, models state under `/var/lib/llama-cpp/`, and the API key at
  `/etc/llama-cpp/apikey`. Do not reintroduce `/usr/local/...` paths — the
  llamora repo's `config.sh`/anaconda glue references the installed locations.
- **The dummy RPM handoff**: the llamora repo installs a dummy `llamora-base`
  `0.0.1` and enables the Copr repo, so the first `dnf upgrade` pulls the real
  RPM from here. Keep the version here above `0.0.1` and keep the spec
  name `llamora-base` or the handoff breaks.
- **License**: the spec says `MIT` (the llamora repo's `COPYING`/README
  mention GPL-3.0 for the ISO content); keep the spec honest when adding
  third-party code.
- The `Requires` list contains a few duplicates (`hplip`,
  `system-config-printer-udev`) and pulls in apps the ISO deliberately trims
  (`dragon`, `elisa-player`, `plasma-discover-offline-updates`) — that is
  intentional (small ISO, complete installed system), but clean up duplicates
  when touching that section.

## References

- Llamora ISO repo (KIWI NG build + dummy RPM): https://github.com/BeefAndPoultry/llamora
- Copr repo: https://copr.fedorainfracloud.org/coprs/beefandpoultry/llamora-base
- llama.cpp: https://github.com/ggml-org/llama.cpp
- pi coding agent: https://github.com/earendil-works/pi-coding-agent
- ksystemstats plugin details: [`plugins/ksystemstats-llamacpp/AGENTS.md`](plugins/ksystemstats-llamacpp/AGENTS.md)