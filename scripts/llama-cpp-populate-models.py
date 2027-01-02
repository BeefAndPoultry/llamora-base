#!/usr/bin/env python3
"""Pick a model preset from this machine's specs and write models.ini.

The output path is /var/lib/llamora/models.ini, a plain root-owned,
world-readable location. The script runs as root from the llama-server unit's
ExecStartPre (+ prefix) before the server (a DynamicUser) starts.

GPU detection runs the sibling ``quick-bench.py`` (which writes a zero-weight
Tiny-LLM-shaped GGUF, runs ``llama-bench`` against it and prints a throughput
**score**); llama-bench reports the GPU name and total VRAM in its log output.
The result (GPU name, VRAM, score) is cached in ``/var/lib/llamora/`` and only
re-measured when the GPU's PCI IDs (read from sysfs) change, so model selection
is stable across boots instead of jittering around a tier's ``min_score``.
If the benchmark cannot run, VRAM falls back to 0 GiB and the score to unknown,
so only no-gpu tiers (and tiers without ``min_score``) are considered.
"""
import configparser
import glob
import json
import os
import re
import shutil
import subprocess
import sys

MODELS_INI = "/var/lib/llamora/models.ini"
# llama.cpp HF cache root (matches the llama-server service's HF cache path)
HF_CACHE = "/var/cache/llama-server/huggingface/hub"
USER_MODELS_GLOB = "/home/*/.llama-cpp/models.ini"
# Optional config file for overriding hardware detection values
OVERRIDE_CONF = "/etc/llamora/models-override.conf"
# Directory whose total disk size is used for model selection
DISK_SIZE_DIR = "/var/cache/llama-server/"
# quick-bench.py lives next to this script (both install to /usr/libexec/llamora)
BENCH_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quick-bench.py")
# Cached benchmark result (gpu_ids/gpu_name/vram_gb/score); rerun only when the
# GPU's PCI IDs change so tier selection never flip-flops between boots.
BENCH_CACHE = "/var/lib/llamora/gpu-bench-cache.json"
BENCH_TIMEOUT = 300  # seconds; the default quick-bench sweep takes ~2 s


# Global list of expanded model presets. add_model_tier() fills this in from
# the nested definitions below, so main() only ever reads a flat list.
_registry = []


def add_model_tier(model):
    """Expand a nested model definition into individual flat presets.

    ``model`` holds the fields shared by every preset of one model -- name,
    hf-repo, hf-file, load-on-startup, and any default ubatch/ctx/flags. Its
    ``"tiers"`` list is a sequence of per-hardware presets; each preset only
    overrides the keys that differ from the base (ctx-size, cache-ram,
    min_ram_gb, min_vram_gb, min_score, moe-* params, ...).

    A preset's optional ``min_score`` (quick-bench throughput score, average of
    llama-bench's avg_ts values) gates selection on GPU/CPU speed: presets
    whose ``min_score`` is above the measured score are skipped, which keeps
    "unbearably slow" machines (e.g. old iGPUs) off presets they cannot run
    well. A preset without ``min_score`` accepts any speed.

    Every preset is written out as a fully-merged flat dict (base fields with
    that preset's values overlaid) and appended to the global registry. To
    *remove* a key inherited from the base (rather than override it), set the
    preset's value to ``None`` -- ``None`` means "delete this key".
    """
    base = {k: v for k, v in model.items() if k != "tiers"}
    for preset in model.get("tiers", []):
        tier = dict(base)
        for key, value in preset.items():
            if value is None:
                tier.pop(key, None)
            else:
                tier[key] = value
        _registry.append(tier)


def get_mem_gb():
    """System RAM in GiB from /proc/meminfo."""
    with open("/proc/meminfo") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / (1024 ** 2)
    return 0.0


def get_disk_size_gb(path):
    """Total disk size in GiB at the given path (walking up ancestors).

    Models are downloaded into the llama.cpp cache directory, so that is the
    filesystem whose total size must satisfy a preset's ``min_space``. We walk
    up to the nearest existing ancestor so the check works even before the
    directory is created.
    """
    while not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            return float("inf")
        path = parent
    return shutil.disk_usage(path).total / (1024 ** 3)


def model_is_cached(tier):
    """True if the model's .gguf already exists in the HF cache.

    llama.cpp stores downloads under
    ``<HF_CACHE>/models--<owner>--<repo>/snapshots/<hash>/<file>.gguf``
    (``owner/repo`` has the slash replaced by ``--``). If the file is already
    present there we don't need to download it, so no disk space is required.
    """
    repo = tier.get("hf-repo")
    hf_file = tier.get("hf-file")
    if not repo or not hf_file:
        return False
    models_dir = os.path.join(HF_CACHE, "models--" + repo.replace("/", "--"))
    snapshots = os.path.join(models_dir, "snapshots")
    if not os.path.isdir(snapshots):
        return False
    # Any snapshot revision containing the file counts as cached
    for revision in os.listdir(snapshots):
        if os.path.exists(os.path.join(snapshots, revision, hf_file)):
            return True
    return False


def disable_cow_and_compression():
    """Best-effort: turn off copy-on-write and compression on the model cache.

    On btrfs the NoCoW flag set on a directory is inherited by every file
    created beneath it, and NoCoW files are never compressed, so applying it
    once -- before llama-server downloads/writes any model -- keeps model files
    off the copy-on-write path (less fragmentation and write overhead). Needs
    root: the llama-server service runs this script via ``ExecStartPre=+``.

    Never fails the service: skips when chattr is unavailable and logs a warning
    when the filesystem doesn't support the flags (e.g. non-btrfs).
    """
    # llama.cpp cache root (the llama-server service sets CacheDirectory=llama-server
    # and exports XDG_CACHE_HOME to it); model GGUFs are downloaded underneath.
    cache_dir = "/var/cache/private/llama-server"

    try:
        subprocess.run(
            ["chattr", "+C", "-c", cache_dir],
            check=True, capture_output=True, text=True, timeout=10,
        )
    except subprocess.CalledProcessError as exc:
        # Non-fatal: e.g. the filesystem does not support the flags.
        detail = (exc.stderr or "").strip() or str(exc)
        print(f"Warning: chattr +C -c {cache_dir} failed: {detail}", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Warning: could not run chattr on {cache_dir}: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"Warning: unexpected error while setting chattr on {cache_dir}: {exc}", file=sys.stderr)


def has_enough_space(tier, disk_gb):
    """Whether we have enough space (or an already-cached model) for this tier.

    A tier's ``min_space`` (GiB of disk space needed to fetch the .gguf) must
    fit within the total disk size ``disk_gb``. Tiers without a ``min_space``
    -- or whose model is already in the HF cache, so no download is needed --
    are always accepted.
    """
    if model_is_cached(tier):
        return True
    needed = tier.get("min_space")
    if needed is None:
        return True
    return disk_gb >= needed


def collect_user_models():
    """Parse the /home/*/.llama-cpp/models.ini of every user.

    Returns ``{model_name: (source_path, {key: value})}`` for every model
    section found in any user's file; the ``[*]`` global section is skipped
    (the system preset supplies its own globals). Model names must be unique:
    a name defined in more than one user file keeps the first definition
    (files are read in sorted order) and warns about the clash. Files that
    cannot be read or parsed are skipped with a warning.

    Note: this script normally runs as the llama-server DynamicUser, which
    cannot read private home directories (0700), so per-user models are only
    picked up when the script runs as root (or the homes are readable).
    """
    models = {}
    for path in sorted(glob.glob(USER_MODELS_GLOB)):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str  # preserve original key case
        try:
            # read_file() (unlike read()) raises on unreadable files so we
            # can warn instead of silently skipping them.
            with open(path, encoding="utf-8") as fh:
                parser.read_file(fh)
        except (OSError, configparser.Error) as exc:
            print(f"Warning: could not parse {path}: {exc}", file=sys.stderr)
            continue
        for section in parser.sections():
            if section == "*":
                continue
            if section in models:
                print(f"Warning: model '{section}' in {path} clashes with "
                      f"{models[section][0]}; keeping the first definition",
                      file=sys.stderr)
                continue
            models[section] = (path, dict(parser.items(section)))
    return models


def get_gpu_ids():
    """Stable hardware key for the installed GPU(s), or None.

    The human-readable GPU name is only reported by llama-bench itself, so the
    cache validity check uses the GPUs' PCI vendor:device IDs from sysfs
    instead -- free to read, no external tools, and stable across boots. The
    IDs of every DRM card are combined (sorted) so a multi-GPU machine keys on
    the whole set.
    """
    ids = []
    for vendor_path in sorted(glob.glob("/sys/class/drm/card*/device/vendor")):
        try:
            with open(vendor_path) as fh:
                vendor = fh.read().strip()
            with open(os.path.join(os.path.dirname(vendor_path), "device")) as fh:
                devid = fh.read().strip()
        except OSError:
            continue
        ids.append(f"{vendor}:{devid}")
    return ",".join(ids) if ids else None


def load_bench_cache():
    """The cached benchmark result, or None if missing/invalid.

    Valid means: gpu_ids present, gpu_name present, and both vram_gb and score
    are numbers.
    """
    try:
        with open(BENCH_CACHE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if (isinstance(data, dict)
            and data.get("gpu_ids") and data.get("gpu_name")
            and isinstance(data.get("vram_gb"), (int, float))
            and isinstance(data.get("score"), (int, float))):
        return data
    return None


def save_bench_cache(gpu_ids, gpu_name, vram_gb, score):
    """Write the benchmark result cache (best-effort; never fails the run)."""
    data = {"gpu_ids": gpu_ids, "gpu_name": gpu_name,
            "vram_gb": vram_gb, "score": score}
    try:
        os.makedirs(os.path.dirname(BENCH_CACHE), exist_ok=True)
        with open(BENCH_CACHE, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
            fh.write("\n")
        os.chmod(BENCH_CACHE, 0o644)
    except OSError as exc:
        print(f"Warning: could not write {BENCH_CACHE}: {exc}", file=sys.stderr)


def _parse_vram_from_devices_output(output, gpu_name):
    """Parse VRAM in GiB from quick-bench's --list-devices output.

    Parses the "Available devices:" output format:
        Available devices:
          CUDA0: NVIDIA GeForce RTX 2080 (7792 MiB, 605 MiB free)

    Returns total VRAM in GiB for the matched GPU, or 0.0 if not found.
    """
    for line in output.splitlines():
        m = re.search(r"^\s+\S+:\s+(.+?)\s+\((\d+)\s+MiB,\s*\d+\s+MiB\s+free\)",
                      line)
        if m and m.group(1).strip() == gpu_name:
            return int(m.group(2)) / 1024.0
    return 0.0


def run_quick_bench():
    """Run quick-bench.py; return (gpu_name, vram_gb, score).

    Parsing sources (see quick-bench.py's output contract):
    * GPU name -- the ``gpu_info`` field of the llama-bench JSON on stdout
      (fallback: llama-bench's "Device N: <name>," log line on stderr);
    * VRAM -- parsed from quick-bench's ``--list-devices`` output (printed to
      stdout before the benchmark);
    * score -- the number quick-bench prints after its final
      "score (average of N avg_ts values):" line.

    Any field that cannot be parsed comes back as None (VRAM as 0.0) with a
    warning; the caller decides how to cope.
    """
    if not os.path.isfile(BENCH_SCRIPT):
        print(f"Warning: {BENCH_SCRIPT} not found; skipping GPU benchmark",
              file=sys.stderr)
        return None, 0.0, None
    try:
        proc = subprocess.run(
            [sys.executable, BENCH_SCRIPT],
            capture_output=True, text=True, timeout=BENCH_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Warning: could not run {BENCH_SCRIPT}: {exc}", file=sys.stderr)
        return None, 0.0, None
    if proc.returncode != 0:
        print(f"Warning: {BENCH_SCRIPT} exited {proc.returncode}:\n"
              f"{proc.stderr}", file=sys.stderr)
        return None, 0.0, None

    gpu_name = None
    m = re.search(r'"gpu_info":\s*"([^"]+)"', proc.stdout)
    if m:
        gpu_name = m.group(1)
    elif (m := re.search(r"Device \d+: ([^,]+),", proc.stderr)):
        gpu_name = m.group(1).strip()

    # VRAM comes from quick-bench's --list-devices output (printed to stdout)
    vram_gb = 0.0
    if gpu_name is not None:
        vram_gb = _parse_vram_from_devices_output(proc.stdout, gpu_name)

    score = None
    if (m := re.search(
            r"score \(average of \d+ avg_ts values\):\s*\n([0-9.]+)",
            proc.stdout)):
        score = float(m.group(1))

    if gpu_name is None:
        print("Warning: could not parse GPU name from benchmark output",
              file=sys.stderr)
    if score is None:
        print("Warning: could not parse benchmark score from output",
              file=sys.stderr)
    return gpu_name, vram_gb, score


def detect_gpu():
    """Return (gpu_name, vram_gb, score), using the cache when the GPU is unchanged.

    The benchmark is only re-run when the GPU's PCI IDs differ from the cached
    ones (or no usable cache exists), so a machine sitting near a tier's
    ``min_score`` cutoff always selects the same preset instead of jittering
    with benchmark noise. On benchmark failure this returns
    ``(None, 0.0, None)`` -- no VRAM, unknown speed.
    """
    gpu_ids = get_gpu_ids()
    cache = load_bench_cache()
    if cache is not None and gpu_ids is not None and cache["gpu_ids"] == gpu_ids:
        print(f"Using cached benchmark for {cache['gpu_name']} "
              f"(score {cache['score']:.1f}); GPU unchanged")
        return cache["gpu_name"], cache["vram_gb"], cache["score"]

    gpu_name, vram_gb, score = run_quick_bench()
    if gpu_name is not None and score is not None and gpu_ids is not None:
        save_bench_cache(gpu_ids, gpu_name, vram_gb, score)
    return gpu_name, vram_gb, score


def write_models_ini(model, sleep_idle_seconds=None, gpu_name=None):
    # Intel UHD/HD iGPUs: flash-attn is unreliable on Intel's backends and the
    # quantized KV caches misbehave there, so force flash-attn off, a small
    # ubatch and f16 K/V caches in the global [*] section.
    intel_gpu = bool(gpu_name) and (
        "Intel(R) UHD Graphics" in gpu_name
        or "Intel(R) HD Graphics" in gpu_name
    )
    cache_k = "f16" if intel_gpu else "q8_0"
    cache_v = "f16" if intel_gpu else "q8_0"
    reasoning_budget = "2000" if intel_gpu else "5000"

    lines = []
    lines.append(f"""
[*]
models-max = 1
load-mode = mmap
lazy-mode = on
parallel = 1
no-mmproj-offload = true
dedup-cache-models = true
stop-timeout = 60
ctx-size = 65536
cache-type-k = {cache_k}
cache-type-v = {cache_v}
moe-cache-fit = true
moe-cache-cpu-share = 0.5
cache-ram = 2000
reasoning-budget = {reasoning_budget}
reasoning-budget-message = ' [Reasoning budget exhausted. Proceeding to final response...]'
predict = 25000
""")

    if intel_gpu:
        lines.append("flash-attn = off")
        lines.append("ubatch-size = 128")

    # Add sleep-idle-seconds if specified
    if sleep_idle_seconds is not None:
        lines.append(f"sleep-idle-seconds = {sleep_idle_seconds}")
    lines.append('')
    
    # Add the models users configured in /home/*/.llama-cpp/models.ini so they
    # stay served alongside the system-selected one. The selected model's
    # section comes first (pi-config-sync treats the first non-'*' section as
    # the active preset). Names must be unique: a user model clashing with the
    # selected model's name is skipped with a warning rather than merged or
    # overriding it.
    models = {
        model["name"]: {
            key: value for key, value in model.items()
            if key not in ("name", "min_ram_gb", "min_vram_gb", "min_space",
                           "min_score")
        },
    }
    for name, (path, params) in collect_user_models().items():
        if name in models:
            print(f"Warning: model '{name}' in {path} clashes with the "
                  f"selected preset model; skipping it (names must be unique)",
                  file=sys.stderr)
            continue
        models[name] = params

    for index, (name, params) in enumerate(models.items()):
        if index > 0:
            lines.append("")
        lines.append(f"[{name}]")
        for key, value in params.items():
            # emit booleans as lowercase true/false; everything else str()'s naturally
            value = str(value).lower() if isinstance(value, bool) else value
            lines.append(f"{key} = {value}")

    os.makedirs(os.path.dirname(MODELS_INI), exist_ok=True)
    with open(MODELS_INI, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(MODELS_INI, 0o644)


def parse_bool(value):
    """Parse a config-file boolean; raises ValueError on unrecognized input."""
    v = value.strip().lower()
    if v in ('1', 'true', 'yes', 'on'):
        return True
    if v in ('0', 'false', 'no', 'off'):
        return False
    raise ValueError(value)


def load_override_conf():
    """Load override settings from /etc/llamora/models-override.conf.
    
    Returns a dict with optional keys: mem_gb, vram_gb, disk_gb, write, sleep_idle_seconds.
    Returns empty dict if config file doesn't exist or can't be parsed.
    
    ``write`` (bool) controls whether a selected preset is written to
    models.ini; set write=false to keep a hand-tuned models.ini untouched.
    
    ``sleep_idle_seconds`` (int) enables automatic server shutdown after being
    idle for the specified number of seconds. Disabled by default.
    """
    overrides = {}
    if not os.path.isfile(OVERRIDE_CONF):
        return overrides
    
    try:
        with open(OVERRIDE_CONF, 'r', encoding='utf-8') as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                # Skip empty lines and comments
                if not line or line.startswith('#'):
                    continue
                
                # Parse key=value format
                if '=' not in line:
                    print(f"Warning: invalid line {line_num} in {OVERRIDE_CONF}: {line}",
                          file=sys.stderr)
                    continue
                
                key, value = line.split('=', 1)
                key = key.strip().lower()
                value = value.strip()
                
                # Map config keys to internal names
                if key in ('mem_gb', 'mem-gb'):
                    try:
                        overrides['mem_gb'] = float(value)
                    except ValueError:
                        print(f"Warning: invalid mem_gb value '{value}' in {OVERRIDE_CONF}",
                              file=sys.stderr)
                elif key in ('vram_gb', 'vram-gb'):
                    try:
                        overrides['vram_gb'] = float(value)
                    except ValueError:
                        print(f"Warning: invalid vram_gb value '{value}' in {OVERRIDE_CONF}",
                              file=sys.stderr)
                elif key in ('disk_gb', 'disk-gb'):
                    try:
                        overrides['disk_gb'] = float(value)
                    except ValueError:
                        print(f"Warning: invalid disk_gb value '{value}' in {OVERRIDE_CONF}",
                              file=sys.stderr)
                elif key == 'write':
                    try:
                        overrides['write'] = parse_bool(value)
                    except ValueError:
                        print(f"Warning: invalid write value '{value}' in {OVERRIDE_CONF}; "
                              "expected true/false", file=sys.stderr)
                elif key in ('sleep-idle-seconds', 'sleep_idle_seconds'):
                    try:
                        overrides['sleep_idle_seconds'] = int(value)
                    except ValueError:
                        print(f"Warning: invalid sleep-idle-seconds value '{value}' in {OVERRIDE_CONF}; "
                              "expected integer", file=sys.stderr)
                else:
                    print(f"Warning: unknown key '{key}' in {OVERRIDE_CONF}", file=sys.stderr)
    except (OSError, IOError) as e:
        print(f"Warning: could not read {OVERRIDE_CONF}: {e}", file=sys.stderr)
    
    return overrides


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    dry_run = "--dry-run" in argv or "-n" in argv

    def take_value(flag):
        if flag in argv:
            idx = argv.index(flag)
            try:
                return float(argv[idx + 1])
            except (IndexError, ValueError):
                print(f"Error: {flag} expects a number", file=sys.stderr)
                sys.exit(2)

    # Load override config file (takes precedence over auto-detection)
    config_overrides = load_override_conf()
    
    # Command-line arguments take highest precedence
    mem_gb = take_value("--mem-gb") or config_overrides.get('mem_gb') or get_mem_gb()
    disk_gb = take_value("--disk-gb") or config_overrides.get('disk_gb') or get_disk_size_gb(DISK_SIZE_DIR)

    # GPU name/VRAM/score come from quick-bench (cached until the GPU changes),
    # unless --vram-gb or the override config pins VRAM explicitly.
    vram_override = take_value("--vram-gb") or config_overrides.get('vram_gb')
    if vram_override is not None:
        vram_gb = vram_override
        gpu_name, score = None, None
    else:
        gpu_name, vram_gb, score = detect_gpu()

    # write=false in the config file (or --no-write on the command line) keeps
    # an existing, possibly hand-tuned models.ini untouched
    no_write = "--no-write" in argv or config_overrides.get('write') is False

    # sleep-idle-seconds from config file (disabled by default)
    sleep_idle_seconds = config_overrides.get('sleep_idle_seconds')

    # Keep the model cache off the btrfs copy-on-write/compressed path. Done on
    # every service start (idempotent, no-op on non-btrfs) before llama-server
    # downloads anything, so new model files inherit the NoCoW flag.
    disable_cow_and_compression()

    if dry_run:
        print("Dry run selected model preset only (no models.ini written)")
    elif no_write:
        print("models.ini will NOT be overwritten (write=false / --no-write)")
    elif "--mem-gb" in argv or "--vram-gb" in argv or "--disk-gb" in argv:
        print("Using --mem-gb/--vram-gb/--disk-gb overrides instead of hardware detection")
    elif config_overrides:
        print(f"Using overrides from {OVERRIDE_CONF}: {config_overrides}")

    print(f"Detected {mem_gb:.1f} GiB RAM, {vram_gb:.1f} GiB VRAM, "
          f"{disk_gb:.1f} GiB total disk on {DISK_SIZE_DIR}")
    if gpu_name:
        score_str = f"{score:.1f}" if score is not None else "unknown"
        print(f"Detected GPU '{gpu_name}' with benchmark score {score_str}")

    for tier in _registry:
        if mem_gb >= tier["min_ram_gb"] and vram_gb >= tier["min_vram_gb"]:
            min_score = tier.get("min_score")
            if min_score is not None and (score is None or score < min_score):
                print(f"Skipping {tier['name']}: score "
                      f"{'unknown' if score is None else f'{score:.1f}'} "
                      f"below min_score {min_score}", file=sys.stderr)
                continue
            if not has_enough_space(tier, disk_gb):
                print(f"Skipping {tier['name']}: only "
                      f"{disk_gb:.1f} GiB total disk", file=sys.stderr)
                continue
            tier["alias"] = "default"
            print('Selected model preset:', repr(tier))
            if not dry_run and not no_write:
                write_models_ini(tier, sleep_idle_seconds, gpu_name)
            return 0

    print("No matching tier found", file=sys.stderr)
    return 1


# TODO: next llama release we can do https://huggingface.co/bartowski/Inkling-2-Mini-GGUF ? but it's a bit slower with more active params, might at least be better for people with 16GB RAM 12+GB RAM?

add_model_tier({
    "name": "qwen4-35b",
    "hf-repo": "unsloth/Qwen4-35B-A3B-GGUF",
    # Shard 1 of 2; llama.cpp reads the shard count from the GGUF header and pulls the sibling
    "hf-file": "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
    "load-on-startup": True,
    "spec-type": "none",
    # Context/ubatch mirror Tiel's IQ4_XS base tier, which shares this 35B-A3B MoE layout
    "ctx-size": 73728,
    "cache-ram": 2500,
    "min_ram_gb": 30,
    "min_space": 100,
    "min_score": 10000,
    "tiers": [
        {"min_ram_gb": 60, "min_vram_gb": 40,   "ctx-size": 153600, "moe-cache-cpu-share": 0, "no-mmproj-offload": False, "cache-type-k": "f16", "cache-type-v": "f16", "cache-ram": 8000, "parallel": 3,},
        {"min_ram_gb": 44, "min_vram_gb": 40,   "ctx-size": 153600, "moe-cache-cpu-share": 0, "no-mmproj-offload": False, "cache-type-k": "f16", "cache-type-v": "f16", "cache-ram": 4000, "parallel": 3,},

        {"min_ram_gb": 60, "min_vram_gb": 30,   "ctx-size": 153600, "moe-cache-cpu-share": 0, "no-mmproj-offload": False, "cache-type-k": "f16", "cache-type-v": "f16", "cache-ram": 8000, "parallel": 2,},
        # 44 GB RAM / 30 GB VRAM - unquantized KV, deepest ctx (Q4_K_M)
        {"min_ram_gb": 44, "min_vram_gb": 30,   "ctx-size": 131072, "moe-cache-cpu-share": 0, "no-mmproj-offload": False, "cache-type-k": "f16", "cache-type-v": "f16", "cache-ram": 4000, "parallel": 2,},
        # 31 GB RAM / 22 GB VRAM - unquantized KV, deepest ctx (Q4_K_M)
        {"min_ram_gb": 31, "min_vram_gb": 22,   "ctx-size": 131072, "moe-cache-cpu-share": 0, "no-mmproj-offload": False, "cache-type-k": "f16", "cache-type-v": "f16", "cache-ram": 3000,},
        # 31 GB RAM / 15 GB VRAM - Q8 KV offload to CPU
        {"min_ram_gb": 31, "min_vram_gb": 15,   "ctx-size": 81920,  "moe-cache-cpu-share": 0, "no-mmproj-offload": False},
        # 31 GB RAM / 11.5 GB VRAM - Q8 KV offload to CPU
        {"min_ram_gb": 31, "min_vram_gb": 11.5, "ctx-size": 79872,},
        # 30 GB RAM / 7.5 GB VRAM - UD-Q3_K_XL (120 GB disk)
        {"min_vram_gb": 7.5, "hf-file": "UD-IQ3_XXS/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf", "ctx-size": 65536, "moe-cache-cpu-share": 0.8},
    ],
})

#{
#    "name": "gemma4-e4b",
#    "hf-repo": "google/gemma-4-E4B-it-qat-q4_0-gguf",
#    "ctx-size": 16384, # 6.1 GB VRAM at 16384 ctx, 6.7 GB VRAM at 65536 ctx
#    "cache-type-k": "q8_0",
#    "cache-type-v": "q8_0",
#    "load-on-startup": True,
#    "min_ram_gb": 11,
#    "min_vram_gb": 7.5,
#}

add_model_tier({
    "name": "minicpm5-15b",
    "hf-repo": "bartowski/MiniCPM5-15B-A2.5B-GGUF",
    "hf-file": "MiniCPM5-15B-A2.5B-Q4_K_M.gguf",
    "load-on-startup": True,
    "ctx-size": 65536,
    "cache-ram": 2500,
    "min_ram_gb": 14,
    "min_space": 80, # don't let downloads fill up the user's drive
    "min_score": 10000, # should be better than an old Intel iGPU
    "tiers": [
        {"min_ram_gb": 22, "min_vram_gb": 5.5, "cache-ram": 4000, "moe-cache-cpu-share": 0.8},
        {"min_vram_gb": 5.5, "moe-cache-cpu-share": 0.8},
    ],
})

# LFM 3 1.7b
# F16: 4.7GB 32768 q8, 5.2GB unquant 65536
# Q8_0 3.8GB 65536 ctx
# Q6_K 3.4GB ctx unquant 65536, 3GB with Q8 KV
# Q4_0 QAD 2.7GB at 65536 Q8 KV, 2.3GB at 16384 Q8 KV, 2.5GB at 32768 Q8 KV, 2.3GB at 16384 Q8 KV, 3GB at 65536 unquant, 3.2GB at 131072 Q8 KV, 3.9GB at 131072 unquant KV
# Q8 KV cache is about 1GB per 128k tokens
# add_model_tier({
#     "name": "lfm3-1.7b",
#     "hf-repo": "LiquidAI/LFM3-1.7B-GGUF",
#     "load-on-startup": True,
#     "tiers": [
#         {"hf-file": "LFM3-1.7B-Q6_K.gguf", "ctx-size": 81920, "min_ram_gb": 14, "min_vram_gb": 7},
#     ],
# })
add_model_tier({
    "name": "lfm3-1.7b",
    "hf-repo": "LiquidAI/LFM3-1.7B-GGUF",
    "hf-file": "LFM3-1.7B-QAD-Q4_0.gguf",
    "load-on-startup": True,
    # KV cache is q8_0 except the top tier; ctx 65536 except the worst tiers. Aggressive use of cache-ram because prefill is probably slow.
    "ctx-size": 65536,
    "tiers": [
        #{"min_ram_gb": 11, "min_vram_gb": 5.5, "min_space": 70, "hf-file": "LFM3-1.7B-Q6_K.gguf", "cache-type-k": "f16", "cache-type-v": "f16", "cache-ram": 1600},
        {"min_ram_gb": 15, "min_vram_gb": 3.5,  "cache-ram": 3000, "cache-type-k": "f16", "cache-type-v": "f16"}, # GTX 970, llama-fit-params says 2099 MB

        {"min_ram_gb": 15, "min_vram_gb": 2.7,  "cache-ram": 3000}, # 1060 3GB, 780. llama-fit-params says 1736 MB
        {"min_ram_gb": 11, "min_vram_gb": 2.7,  "cache-ram": 2000},
        {"min_ram_gb": 7,  "min_vram_gb": 2.7,  "cache-ram": 900},

        {"min_ram_gb": 15, "min_vram_gb": 0,    "ctx-size": 32768, "ubatch-size": 128, "cache-ram": 3000, "reasoning-budget": 1000}, # llama-fit-params says 1275 MB
        {"min_ram_gb": 11, "min_vram_gb": 0,    "ctx-size": 32768, "ubatch-size": 128, "cache-ram": 2000, "reasoning-budget": 1000},
        {"min_ram_gb": 7,  "min_vram_gb": 0,    "ctx-size": 32768, "ubatch-size": 128, "cache-ram": 900, "reasoning-budget": 1000}, # sized for 2 full contexts (413 MB each)
        {"min_ram_gb": 0,  "min_vram_gb": 0,    "ctx-size": 32768, "ubatch-size": 128, "cache-ram": 600, "reasoning-budget": 1000},
    ],
})

if __name__ == "__main__":
    sys.exit(main())
