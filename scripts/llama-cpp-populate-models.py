#!/usr/bin/env python3
"""Pick a model preset from this machine's specs and write models.ini.

The output path is /var/lib/llama-cpp/models.ini, inside the llama.cpp
StateDirectory. That matters because the systemd service runs as a DynamicUser
(no root), so we cannot write into /etc here -- only inside the user-owned
StateDirectory.

VRAM is read from "dedicated video memory" via `glxinfo`. If that
string is unavailable the script tries `nvidia-smi`, then AMD/Intel sysfs, and
finally falls back to 0 GiB so only integrated/no-gpu tiers are considered.
"""
import configparser
import glob
import os
import re
import shutil
import subprocess
import sys

MODELS_INI = "/var/lib/llama-cpp/models.ini"
# llama.cpp HF cache root (matches the llama-server service's HF cache path)
HF_CACHE = "/var/cache/llama-server/huggingface/hub"
USER_MODELS_GLOB = "/home/*/.llama-cpp/models.ini"
# Optional config file for overriding hardware detection values
OVERRIDE_CONF = "/etc/llamora/models-override.conf"
# Directory whose total disk size is used for model selection
DISK_SIZE_DIR = "/var/cache/llama-server/"

# TODO: use llama-bench --hf-repo mradermacher/Tiny-LLM-GGUF --hf-file Tiny-LLM.IQ4_XS.gguf -p 4096 to determine speed
""" Benchmark results look like this for an RTX 2080:
| model                          |       size |     params | backend    | ngl |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | --------------: | -------------------: |
| llama ?B IQ4_XS - 4.25 bpw     |   9.89 MiB |    12.99 M | CUDA       |  -1 |          pp4096 |  310068.02 ± 5274.59 |
| llama ?B IQ4_XS - 4.25 bpw     |   9.89 MiB |    12.99 M | CUDA       |  -1 |           tg128 |      5677.90 ± 42.00 |

old Intel iGPU gets 28459 pp, 444 tg

or maybe we can get enough info from vulkaninfo to skip the benchmark, we just need to know if the computer is unbareably slow like that old Intel iGPU
"""

def parse_eglinfo_vram():
    """Return dedicated VRAM in GiB from `glxinfo`, or None if absent.

    On unified-memory hardware there is no "Dedicated video memory" line. The
    "Total available memory" line is used instead. Note that eglinfo's
    "Renderbuffer free aux. memory" fluctuates with what is currently loaded,
    so it is no longer used.

    Unified memory is shared with the rest of the system, so the raw total
    overstates what is actually usable as VRAM. We apply a conservative
    heuristic: max(total - 10 GiB, total / 2).
    """
    eglinfo = shutil.which("eglinfo")
    if not eglinfo:
        return None
    try:
        out = subprocess.run(
            [eglinfo], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None

    unified = False
    renderbuffer = None
    for line in out.splitlines():
        line = line.strip()
        if line == "Unified memory: yes":
            unified = True # TODO: exclude --moe-cache-mib for unified memory?
        if line.startswith("Dedicated video memory:"):
            parts = line.split(":")
            if len(parts) < 2:
                return None
            try:
                value, unit = parts[1].strip().split()
            except ValueError:
                return None
            try:
                size = float(value)
            except ValueError:
                return None
            if size is None or size <= 0:
                continue
            unit = unit.lower()
            if unit == "mb":
                return size / 1024.0
            if unit == "gb":
                return size
            print(f"Unknown VRAM unit '{unit}' from glxinfo", file=sys.stderr)
            return None
        if line.startswith("Total available memory:"):
            # e.g. "Total available memory: 32017 MB"
            total = line.split(":", 1)[1].split(",")[0].strip()
            try:
                value, unit = total.split()
            except ValueError:
                continue
            try:
                size = float(value)
            except ValueError:
                continue
            unit = unit.lower()
            if unit == "mb":
                size /= 1024.0
            elif unit != "gb":
                print(f"Unknown VRAM unit '{unit}' from eglinfo", file=sys.stderr)
                continue
            renderbuffer = size
    if renderbuffer is not None:
        # Conservative estimate of usable VRAM on unified memory
        renderbuffer = max(renderbuffer - 10.0, renderbuffer / 2.0)
    return renderbuffer


def detect_vram_mb():
    """Total + free VRAM in MiB from ``llama-server --list-devices``.

    The service's own device list is authoritative for this host and reports
    ``NAME: GPU (totalMiB, freeMiB)``. We take the max total and the min free
    across devices (multiple GPUs are rare here). Returns (total_mib, free_mib);
    (0, 0) when the command is unavailable.
    """
    llama = shutil.which("llama-server")
    if not llama:
        return 0, 0
    try:
        out = subprocess.run(
            [llama, "--list-devices"], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0, 0
    pat = re.compile(
        r"^\s*(\S+):\s+(?:.*?)\s+\((\d+)\s*MiB,\s*(\d+)\s*MiB free\)"
    )
    totals, frees = [], []
    for line in out.splitlines():
        m = pat.match(line)
        if m:
            totals.append(int(m.group(2)))
            frees.append(int(m.group(3)))
    if not totals:
        return 0, 0
    return max(totals), min(frees)


def detect_vram_gb():
    """Best-effort VRAM in GiB. Returns 0 when detection fails entirely."""
    total, free = detect_vram_mb()
    if total:
        return total / 1024.0
    return parse_eglinfo_vram() or 0.0


# Pre-measured footprints from `llama-fit-params --hf-repo ... --hf-file ... -ngl 999 -fitp on --log-disable`.
# Keyed by (name, hf-file, cpu-moe, ctx, ubatch, ctk, ctv, moe-mib, share); values are
# (dev_model, dev_ctx, dev_comp, host_model, host_ctx, host_comp) in MiB.
# Columns of the fit-params output: NAME model_mb context_mb compute_mb (MiB).
# model_mb = weights, context_mb = KV cache, compute_mb = compute/workspace buffer.
BASE_CPU_MOE = {"qwen4-35b": True, "minicpm5-15b": True, "lfm3-1.7b": False}
VRAM_LOOKUP = {
    ("qwen4-35b", "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", True, 131072, 2048, None, None, None, None): (2441, 3263, 2080, 30536, 0, 210),
    ("qwen4-35b", "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", True, 131072, 3072, None, None, 10000, None): (2441, 13260, 2080, 30536, 0, 210),
    ("qwen4-35b", "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", True, 81920, 2048, "q8_0", "q8_0", 6000, 0.2): (2441, 8060, 2079, 30536, 0, 161),
    ("qwen4-35b", "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", True, 79872, 2048, "q8_0", "q8_0", 4000, 0.5): (2441, 6010, 2079, 30536, 0, 159),
    ("qwen4-35b", "UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf", True, 65536, 2048, "q8_0", "q8_0", 3000, 0.5): (2324, 4661, 2143, 26651, 0, 145),
    ("qwen4-35b", "UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf", True, 65536, 768, "q8_0", "q8_0", 2100, 0.8): (2324, 3761, 780, 26651, 0, 55),
    ("minicpm5-15b", "MiniCPM5-15B-A2.5B-Q4_K_M.gguf", True, 65536, 2048, "q8_0", "q8_0", 3000, 0.5): (1185, 954, 1340, 8132, 0, 320),
    ("minicpm5-15b", "MiniCPM5-15B-A2.5B-Q4_K_M.gguf", True, 65536, 2048, "q8_0", "q8_0", 1000, 0.8): (1185, 1889, 1340, 8132, 0, 320),
    ("minicpm5-15b", "MiniCPM5-15B-A2.5B-Q4_K_M.gguf", True, 65536, 2048, "q8_0", "q8_0", 2000, 0.7): (1185, 2949, 1340, 8132, 0, 320),
    ("minicpm5-15b", "MiniCPM5-15B-A2.5B-Q4_K_M.gguf", True, 65536, 2048, "q8_0", "q8_0", 1000, 0.8): (1185, 1889, 1340, 8132, 0, 320),
    ("lfm3-1.7b", "LFM3-1.7B-Q6_K.gguf", False, 65536, None, None, None, None, None): (1353, 791, 1329, 205, 0, 329),
    ("lfm3-1.7b", "LFM3-1.7B-QAD-Q4_0.gguf", False, 65536, None, "q8_0", "q8_0", None, None): (993, 421, 1329, 205, 0, 329),
    ("lfm3-1.7b", "LFM3-1.7B-QAD-Q4_0.gguf", False, 65536, None, "q8_0", "q8_0", None, None): (993, 421, 1329, 205, 0, 329),
    ("lfm3-1.7b", "LFM3-1.7B-QAD-Q4_0.gguf", False, 32768, None, "q8_0", "q8_0", None, None): (993, 217, 1201, 205, 0, 201),
}


def _lookup_key(tier):
    return (tier.get("name"), tier.get("hf-file"), _effective_cpu_moe(tier),
            tier.get("ctx-size"), tier.get("ubatch-size"),
            tier.get("cache-type-k"), tier.get("cache-type-v"),
            tier.get("moe-cache-mib"), tier.get("moe-cache-cpu-share"))


def _effective_cpu_moe(tier):
    return tier.get("cpu-moe", BASE_CPU_MOE.get(tier.get("name"), False))


def get_model_vram_mb(tier):
    """Device VRAM (MiB) for a tier's config, from the pre-measured lookup."""
    entry = VRAM_LOOKUP.get(_lookup_key(tier))
    if entry:
        return entry[0] + entry[1] + entry[2]
    return 0


def get_model_ram_mb(tier):
    """Host RAM (MiB) for a tier's config, from the pre-measured lookup."""
    entry = VRAM_LOOKUP.get(_lookup_key(tier))
    if entry:
        return entry[3] + entry[4] + entry[5]
    return 0


def get_model_vram_size(tier):
    """Breakdown (model_mb, context_mb, compute_mb) for a tier's device VRAM."""
    entry = VRAM_LOOKUP.get(_lookup_key(tier))
    if entry:
        return entry[0], entry[1], entry[2]
    return (0, 0, 0)


# Global list of expanded model presets. add_model_tier() fills this in from
# the nested definitions below, so main() only ever reads a flat list.
_registry = []


def add_model_tier(model):
    """Expand a nested model definition into individual flat presets.

    ``model`` holds the fields shared by every preset of one model -- name,
    hf-repo, hf-file, load-on-startup, and any default ubatch/ctx/flags. Its
    ``"tiers"`` list is a sequence of per-hardware presets; each preset only
    overrides the keys that differ from the base (ctx-size, cache-ram,
    min_ram_gb, min_vram_gb, moe-* params, ...).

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


def write_models_ini(model, sleep_idle_seconds=None):
    lines = []
    lines.append("""
[*]
models-max = 1
load-mode = mmap
parallel = 1
no-mmproj-offload = true
dedup-cache-models = true
stop-timeout = 60
ctx-size = 65536
cpu-moe = true
cache-ram = 2000
reasoning-budget = 5000
reasoning-budget-message = ' [Reasoning budget exhausted. Proceeding to final response...]'
predict = 25000""")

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
            if key not in ("name", "min_ram_gb", "min_vram_gb", "min_space")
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
    vram_gb = take_value("--vram-gb") or config_overrides.get('vram_gb') or detect_vram_gb()
    disk_gb = take_value("--disk-gb") or config_overrides.get('disk_gb') or get_disk_size_gb(DISK_SIZE_DIR)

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

    # VRAM budget: use up to min(85% of total VRAM, 95% of currently free VRAM).
    vram_total_mb, vram_free_mb = detect_vram_mb()
    target_mb = min(0.85 * vram_total_mb, 0.95 * vram_free_mb)
    print(f"VRAM budget: {vram_total_mb} MiB total, {vram_free_mb} MiB free, "
          f"target = min(85% total, 95% free) = {target_mb:.0f} MiB "
          f"({target_mb / 1024:.2f} GiB)")

    candidates = []
    for tier in _registry:
        if mem_gb < tier["min_ram_gb"]:
            continue
        if not has_enough_space(tier, disk_gb):
            print(f"Skipping {tier['name']}: only {disk_gb:.1f} GiB total disk", file=sys.stderr)
            continue
        vram_mb = get_model_vram_mb(tier)
        if vram_mb == 0:
            print(f"Skipping {tier['name']}: no VRAM measurement", file=sys.stderr)
            continue
        if vram_gb < tier["min_vram_gb"]:
            print(f"Skipping {tier['name']}: only {vram_gb:.1f} GiB VRAM, "
                  f"need {tier['min_vram_gb']:.1f} GiB", file=sys.stderr)
            continue
        candidates.append((vram_mb, tier))

    if not candidates:
        print("No matching tier found", file=sys.stderr)
        return 1

    # Best fit: the largest footprint that still fits the VRAM budget; if the
    # budget is too tight for any tier, fall back to the smallest (least demanding).
    candidates.sort(key=lambda pair: pair[0])
    fit = [p for p in candidates if p[0] <= target_mb]
    chosen_tier = (fit[-1] if fit else candidates[0])[1]

    tier = chosen_tier
    tier["alias"] = "default"
    dev_model, dev_ctx, dev_comp = get_model_vram_size(tier)
    print('Selected model preset:', repr(tier))
    print(f"  device VRAM: model={dev_model} MB, context={dev_ctx} MB, "
          f"compute={dev_comp} MB (total {dev_model + dev_ctx + dev_comp} MB)")
    if not dry_run and not no_write:
        write_models_ini(tier, sleep_idle_seconds)
    return 0


# TODO: next llama release we can do https://huggingface.co/bartowski/Inkling-2-Mini-GGUF ? but it's a bit slower with more active params, might at least be better for people with 16GB RAM 12+GB RAM?

add_model_tier({
    "name": "qwen4-35b",
    "hf-repo": "unsloth/Qwen4-35B-A3B-GGUF",
    # Shard 1 of 2; llama.cpp reads the shard count from the GGUF header and pulls the sibling
    "hf-file": "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
    "load-on-startup": True,
    "cpu-moe": True,
    "spec-type": "none",
    # Context/ubatch mirror Tiel's IQ4_XS base tier, which shares this 35B-A3B MoE layout
    "ctx-size": 73728,
    "cache-type-k": "q8_0",
    "cache-type-v": "q8_0",
    "cache-ram": 2500,
    "min_ram_gb": 30,
    "tiers": [
        # 44 GB RAM / 30 GB VRAM - unquantized KV, deepest ctx (Q4_K_M)
        {"min_ram_gb": 44, "min_vram_gb": 30, "min_space": 125, "ctx-size": 131072, "cache-type-k": None, "cache-type-v": None, "ubatch-size": 2048, "cpu-moe": None, "cache-ram": 4000},
        # 31 GB RAM / 22 GB VRAM - unquantized KV, deepest ctx (Q4_K_M)
        {"min_ram_gb": 31, "min_vram_gb": 22, "min_space": 125, "ctx-size": 131072, "cache-type-k": None, "cache-type-v": None, "ubatch-size": 3072, "moe-cache-mib": 10000, "cache-ram": 3000},
        # 31 GB RAM / 15 GB VRAM - Q8 KV offload to CPU
        {"min_ram_gb": 31, "min_vram_gb": 15, "min_space": 125, "ctx-size": 81920, "ubatch-size": 2048, "moe-cache-mib": 6000, "moe-cache-cpu-share": 0.2},
        # 31 GB RAM / 11.5 GB VRAM - Q8 KV offload to CPU
        {"min_ram_gb": 31, "min_vram_gb": 11.5, "min_space": 125, "ctx-size": 79872, "ubatch-size": 2048, "moe-cache-mib": 4000, "moe-cache-cpu-share": 0.5},
        # 30 GB RAM / 9 GB VRAM
        {"min_vram_gb": 9, "min_space": 120, "hf-file": "UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf", "ctx-size": 65536, "ubatch-size": 2048, "moe-cache-mib": 3000, "moe-cache-cpu-share": 0.5},
        # 30 GB RAM / 7.5 GB VRAM - UD-Q3_K_XL (120 GB disk)
        #{"min_vram_gb": 7.5, "min_space": 120, "hf-file": "UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf", "ctx-size": 65536, "ubatch-size": 768, "moe-cache-mib": 2100, "moe-cache-cpu-share": 0.8},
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
    "cpu-moe": True,
    "ctx-size": 65536,
    "cache-type-k": "q8_0",
    "cache-type-v": "q8_0",
    "cache-ram": 2500,
    "min_ram_gb": 14,
    "min_space": 90, # don't let downloads fill up the user's drive
    "tiers": [
        {"min_ram_gb": 22, "min_vram_gb": 7.5, "ubatch-size": 2048, "moe-cache-mib": 3000, "moe-cache-cpu-share": 0.5, "cache-ram": 4000,},
        {"min_ram_gb": 22, "min_vram_gb": 5.5, "ubatch-size": 2048, "moe-cache-mib": 1000, "moe-cache-cpu-share": 0.8, "cache-ram": 4000,},
        {"min_vram_gb": 7.5, "ubatch-size": 2048, "moe-cache-mib": 2000, "moe-cache-cpu-share": 0.7},
        {"min_vram_gb": 5.5, "ubatch-size": 2048, "moe-cache-mib": 1000, "moe-cache-cpu-share": 0.8},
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
    "load-on-startup": True,
    # KV cache is q8_0 except the Q6_K tier; ctx 65536 except the deepest tier
    "ctx-size": 65536,
    "cache-type-k": "q8_0",
    "cache-type-v": "q8_0",
    "tiers": [
        {"min_ram_gb": 11, "min_vram_gb": 5.5, "min_space": 80, "hf-file": "LFM3-1.7B-Q6_K.gguf", "cache-type-k": None, "cache-type-v": None, "cache-ram": 1600},
        {"min_ram_gb": 15, "min_vram_gb": 3.5,  "hf-file": "LFM3-1.7B-QAD-Q4_0.gguf", "cache-ram": 3000}, # GTX 970
        {"min_ram_gb": 11, "min_vram_gb": 3.5,  "hf-file": "LFM3-1.7B-QAD-Q4_0.gguf", "cache-ram": 1600}, # GTX 970
        {"min_ram_gb": 7,  "min_vram_gb": 3.5,  "hf-file": "LFM3-1.7B-QAD-Q4_0.gguf", "cache-ram": 800}, # GTX 970
        {"min_ram_gb": 0,  "min_vram_gb": 0,    "hf-file": "LFM3-1.7B-QAD-Q4_0.gguf", "ctx-size": 32768, "cache-ram": 600, "reasoning-budget": 1000},
    ],
})

if __name__ == "__main__":
    sys.exit(main())
