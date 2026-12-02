# AGENTS.md — build, install, test

Working notes for editing and verifying this plugin. Read alongside
[`README.md`](README.md) (user-facing docs) and the router-mode rule in it
(why every server query must key off the currently-**loaded** model).

## What this is

Native C++ `ksystemstats` plugin (`libksystemstats_plugin_llamacpp.so`) that
feeds live telemetry from a **router-mode** `llama-server`. One source folder
builds one `.so`; it is installed in-place, never committed.

Source: `llama_plugin.cpp`, `llama_plugin.h` (plugin logic) +
`metadata.json` (plugin metadata; must ship next to the `.so`).

## Prerequisites (Fedora 45+)

```bash
sudo dnf install -y cmake gcc-c++ extra-cmake-modules \
    qt6-qtbase-devel 'cmake(Qt6Core)' 'cmake(Qt6Network)' \
    'cmake(KF6CoreAddons)' 'cmake(KF6I18n)' \
    libksysguard-devel lm_sensors-devel
```

- `cmake(Qt6Core)` / `cmake(KF6CoreAddons)` / … are package-providers; immune
  to KF6 dev-package name drift.
- `libksysguard-devel` exposes the `SensorPlugin`/`SensorProperty` API and
  pulls in the `kf6-ki18n-devel` the `KF6::I18n` link needs.
- `lm_sensors-devel` provides the unversioned `/usr/lib64/libsensors.so`
  symlink the link step references; without it `make` aborts
  (`No rule to make target '/usr/lib64/libsensors.so'`).

## Build

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
```

Output (also where install copies it from):
`build/lib64/qt6/plugins/ksystemstats/libksystemstats_plugin_llamacpp.so`
with `metadata.json` beside it.

A clean rebuild only when behavior/ABI changes:
```bash
rm -rf build && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j
```

## Install + reload

The `.so` loads **only at daemon startup**. Install into the qt6 plugin dir
and restart the daemon — a copy alone does nothing until it restarts.

```bash
sudo cmake --install build      # installs .so + metadata.json into lib64/qt6/plugins/ksystemstats
```

Then restart the daemon (it detaches):

```bash
pkill -f '[k]systemstats'        # or kill the PID
setsid ksystemstats --remain </dev/null >/dev/null 2>&1 &
```

Verify the file the daemon can see:
`ls -l /usr/lib64/qt6/plugins/ksystemstats/libksystemstats_plugin_llamacpp.so`

## Configuration (no rebuild needed)

- `LLAMA_HOST` / `LLAMA_PORT` → server target (default `http://127.0.0.1:9931`
  from `/etc/sysconfig/llama-server`; `LLAMA_SERVER_URL` wins outright).
- API key → `/etc/llama-cpp/apikey` (override with `LLAMA_API_KEY`).

Every server call must pass `Authorization: Bearer <key>`.

## Debug logging

`debugLogEnabled()` is kept **always on**. Each process writes its own
`${TMPDIR:-/tmp}/ksystemstats-llamacpp-debug-<pid>.log` (the PID is in the
filename so two instances never clobber each other, and the file is forced
world-writable (`chmod 0666`) so a user-session daemon and a `root` one can
both write). Useful greps — substitute the running PID (from `busctl list` or
`ps -eo pid,cmd`) for `<pid>`:

```bash
grep "Prompt speed (realtime" /tmp/ksystemstats-llamacpp-debug-<pid>.log   # prompt t/s
grep "Decode rate" /tmp/ksystemstats-llamacpp-debug-<pid>.log              # decode t/s (EMA, 2 s)
grep "KV cache hit rate\|KV cache tokens" /tmp/ksystemstats-llamacpp-debug-<pid>.log
grep "Slots:" /tmp/ksystemstats-llamacpp-debug-<pid>.log                   # KV fill % + tokens, is_processing
grep "No sensor subscribed" /tmp/ksystemstats-llamacpp-debug-<pid>.log     # subscription gate fired (no client)
```

Note: two daemons can coexist on different buses (the user session used by
`plasma-systemmonitor`, and a separate `root` session). Only the one
`plasma-systemmonitor` subscribes to actually emits sensor values; the other just
logs "No sensor subscribed". Watch the log that matches the PID `plasma-systemmonitor`
talks to (`busctl list` → the user row).

Note: `QString::arg()` renders `%%` literally, so hit-rate lines show e.g.
`87.25%%`; the doubled `%` is cosmetic and does **not** affect the sensor value.

## Testing

Server is router-mode and requires the API key. **Generation payloads must use
the `messages` format** — the server rejects a bare `prompt` field (HTTP 400).
`/metrics` and `/slots` responses contain no `{labels}` braces.

Helper scripts live in `/tmp` (regenerated as needed):

- **Prompt-speed test** — fire a **long fresh prompt** (so the prompt read
  spans several polls) plus a short generation, in a background thread so the
  watch loop runs concurrently. Capture, per poll:
  - `n_prompt_tokens_processed` (used by the prompt-speed derivation; excludes
    cache, freezes at the true prompt length during generation),
  - `n_prompt_tokens` (KV fill source; increments in real time),
  - the plugin's live prompt-speed value.
  Confirm: prompt speed ramps as `n_prompt_tokens_processed` grows during the
  read, then decays smoothly to `0` at idle — **no initial spike** on the first
  `> 0` sample with the `>= 0` guard.

```python
# /tmp/definitive.py — fire long prompt in a thread, poll slots() + log
```

- **KV / decode test** — a long `max_tokens` generation; watch `KV cache
  <pct>%` + tokens climb in the `Slots:` line (KV fill grows by decoded tokens
  each poll) and the `Decode rate 2s-avg = … (decodes/s)` EMA.

Quick smoke check of the server endpoints first (with the key):

```bash
KEY=$(cat /etc/llama-cpp/apikey)
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:9931/slots?model=tiel-35b
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:9931/models
```

## Gotchas learned

- The prompt-speed derivation uses `n_prompt_tokens_processed` (not
  `n_prompt_tokens`); KV Cache Usage still uses `n_prompt_tokens`. Do not
  swap them back.
- Idle guard is `m_promptPrev >= 0` (not `> 0`) — `n_prompt_tokens_processed`
  excludes cache, so the first cached-read sample never spikes.
- Decode-rate value is **rounded to 1 decimal** in `setValue` (and the debug
  log is kept identical); the unit is `UnitCount`/raw, not `UnitRate`.
- The daemon keeps a stale `.so`/log; always restart it and remove the old log
  before a clean test.
