# ksystemstats plugin for llama-server (router mode)

A native C++ `ksystemstats` sensor plugin that feeds
[plasma-systemmonitor](https://kde.org/products/plasma-systemmonitor/) live
telemetry from a **router-mode** [`llama-server`](https://github.com/ggml-org/llama.cpp)
instance — the same service this project runs as a systemd unit
(`root/etc/systemd/system/llama-server.service`, configured by
`root/etc/sysconfig/llama-server`).

The plugin shows up in System Monitor under *Providers → llama.cpp Server*
(all properties live under one *Inference Router* object):

| Object | Property | Prometheus metric / source | Meaning |
|--------|----------|-------------------|---------|
| Inference Router | Model | — | `id` of the one loaded model (text; *Idle*/*Offline* if none) |
| Inference Router | Busy Slots | derived from `/slots` | slots with `is_processing == true` |
| Inference Router | Slots | derived from `/slots` | total slots reported by `/slots` |
| Inference Router | KV Cache | `llamacpp:kv_cache_usage` | KV-cache occupancy, 0–100 |
| Inference Router | KV Cache % | `prompt_tokens_cached_total` ÷ `(cached + uncached)` | KV-cache hit rate, 0–100 |
| Inference Router | KV Tokens | `/slots` `n_prompt_tokens` | KV-fill, raw token count |
| Inference Router | Prompt t/s | `/slots` `n_prompt_tokens_processed` | real-time prompt throughput; tracks the live prompt length as it is read (excludes cached tokens), so it updates continuously instead of only at completion |
| Inference Router | Prompt s/s | `prompt_seconds_total` ÷ `prompt_tokens_total` | overall (lifetime-average) prompt speed |
| Inference Router | Decode s/s | `tokens_predicted_seconds_total` ÷ `tokens_predicted_total` | overall (lifetime-average) decode speed |
| Inference Router | Decode/s | `n_decode_total` delta (EMA ~2 s) | smoothed decode-call rate — stays stable across the bursty generation (the raw `predicted_tokens_seconds` gauge reads 0 during short bursts) |
| Inference Router | Tokens | `llamacpp:tokens_predicted_total` | cumulative tokens predicted |

The plugin is built from the **source** in this folder. The `llamora-base`
COPR RPM build compiles it from the SRPM and installs the `.so` plus
`metadata.json` under `%{_libdir}/qt6/plugins/ksystemstats/`. The image build
also compiles the plugin and copies it into the image overlay at
`root/usr/lib64/qt6/plugins/ksystemstats/` (see the image repository's
`.github/workflows/build.yml`). Do **not** commit a prebuilt binary.

## Why a plugin instead of curl in the panel widget?

`ksystemstats` lets plasma-systemmonitor pull sensor data as native system
statistics — so the llama.cpp numbers appear alongside CPU/memory/disk metrics,
with no polling loop living in the desktop widget. The plugin only touches
`llama-server` while a property is actually subscribed (zero idle overhead).

## Router-mode correctness rule (read this before editing)

`llama-server` can run in **router mode**: several GGUFs are registered in
`models.preset`, but only one is `loaded` at a time. Every query the plugin
makes **must** follow this sequence, or you risk triggering `--models-autoload`
and loading an extra GGUF into VRAM for nothing:

1. `GET /models`, scan for the entry whose `status.value == "loaded"`.
2. Take that entry's `id`.
3. Query `/slots?model=<id>` and `/metrics?model=<id>` **only** for that id.

The plugin never queries `/slots` or `/metrics` for any other model, and never
before it has found the loaded one. If no model is loaded, all sensors go idle.

## Local build / verify

Requires Fedora 45+ development packages (also what CI installs in
`.github/workflows/build.yml`):

```bash
sudo dnf install -y cmake gcc-c++ extra-cmake-modules \
    qt6-qtbase-devel 'cmake(Qt6Core)' 'cmake(Qt6Network)' \
    'cmake(KF6CoreAddons)' 'cmake(KF6I18n)' \
    libksysguard-devel lm_sensors-devel
```

The `cmake(Qt6Core)`, `cmake(KF6CoreAddons)` … specs install any package that
provides those CMake config files and are immune to KF6 dev-package name drift
(e.g. the old `kf6-coreaddons-devel` names no longer resolve on Fedora 45).
`libksysguard-devel` pulls in the `kf6-ki18n-devel` the KF6::I18n link needs as a
dependency.

`lm_sensors-devel` provides the unversioned `/usr/lib64/libsensors.so` linker
symlink: `KSysGuard::SystemStats` (via `libksysguard`) links lm_sensors, and the
plugin's link step references that symlink through CMake's imported target —
without it, make aborts with `No rule to make target '/usr/lib64/libsensors.so'`.
Fedora uses an underscore in this package name (not a hyphen).

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
```

The result is `build/lib64/qt6/plugins/ksystemstats/ksystemstats_plugin_llamacpp.so`
plus `metadata.json` next to it. To install into the system plugin dir for a
manual smoke test:

```bash
sudo cmake --install build   # places .so + metadata.json in lib64/qt6/plugins/ksystemstats
# (re)start plasma-systemmonitor, add "llama.cpp Server" provider, and tick a sensor
```

`KSysGuard::SystemStats` (the `libksysguard-devel` package) is the only thing
that exposes the `SensorPlugin`/`SensorContainer`/`SensorProperty` API the plugin
builds on; everything else is Qt6 + KF6 CoreAddons/I18n.

### Overriding the server target

The plugin reads `LLAMA_HOST`/`LLAMA_PORT` from
`/etc/sysconfig/llama-server` (default `http://127.0.0.1:9931`, matching the
service) and the API key from `/etc/llama-cpp/apikey`. Override either without
rebuilding:

```bash
export LLAMA_SERVER_URL="http://host:port"   # wins outright
# or
export LLAMA_HOST=host LLAMA_PORT=port
export LLAMA_API_KEY=secret                   # overrides the key file
```

This is also what makes the plugin safe to load in CI — with no server running,
`GET /models` fails and every sensor reads "Offline" instead of crashing the
factory.
