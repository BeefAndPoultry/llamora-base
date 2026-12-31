#!/usr/bin/env python3
"""Delete cached llama.cpp models that are no longer needed.

The llama.cpp router (``llama-server --models-preset ...``, as shipped by
llama-server.service) keeps downloaded models in its HF cache and lists
everything it knows - cached downloads *and* preset entries - via
``GET /models``. Over time the cache accumulates models from older presets
(hardware re-detection, tier changes, manual experiments) that nothing loads
anymore. This script removes those stale cache entries through the router's
documented delete API (tools/server/README.md, "DELETE /models"):

    DELETE /models?model={name}

Only models whose ``source`` is ``cache`` can be deleted this way; the server
refuses preset entries itself. The API key from ``/etc/llama-cpp/apikey`` is
sent as ``Authorization: Bearer``; host/port come from
``/etc/sysconfig/llama-server`` (``LLAMA_HOST``/``LLAMA_PORT``).

A model is NEVER deleted when any of these holds:

* it is currently loaded or loading (``status.value`` in ``loaded``/
  ``loading``) - it is in use;
* it is the default model - ``alias = default`` in models.ini, or the
  ``default`` alias reported by the server;
* it is defined in models.ini at all (any section name or alias) - preset
  entries are managed by llama-cpp-populate-models.py, not here;
* it is downloading, has an incomplete download, or is sleeping - busy, or
  one request away from waking;
* the server reports ``can_remove: false``.

Dry run by default: prints what would be deleted and why. Pass ``--apply`` to
actually delete. The server owns the delete API, so when it is unreachable
nothing can be deleted; the script then reports the HF cache directories it
can see on disk and exits non-zero.

Exit codes: 0 = success (dry run or clean apply), 1 = error (server
unreachable, or at least one delete failed).
"""

from __future__ import annotations

import argparse
import configparser
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_KEY_PATH = "/etc/llama-cpp/apikey"
SERVICES_CONFIG_PATH = "/etc/sysconfig/llama-server"
MODELS_INI_PATH = "/var/lib/llamora/models.ini"
# Older installs kept the preset here; only consulted when the new path is absent.
LEGACY_MODELS_INI_PATH = "/var/lib/llama-cpp/models.ini"
# llama.cpp HF cache root (matches llama-cpp-populate-models.py; the service
# sets XDG_CACHE_HOME=/var/cache/llama-server).
HF_CACHE = "/var/cache/llama-server/huggingface/hub"
HOST_DEFAULT = "127.0.0.1"
PORT_DEFAULT = 9931
TIMEOUT_DEFAULT = 10.0
# Deleting is a metadata + file operation; give it more room than a GET.
DELETE_TIMEOUT = 30.0

# status.value values that mean the model must not be touched
IN_USE_STATUSES = frozenset({"loaded", "loading"})
BUSY_STATUSES = frozenset({"downloading", "incomplete", "sleeping"})


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Delete cached llama.cpp models that are neither loaded nor the default model.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually delete the candidates (default: dry run)",
    )
    parser.add_argument(
        "--host",
        help=f"Server host (default: {HOST_DEFAULT} or LLAMA_HOST from sysconfig)",
    )
    parser.add_argument(
        "--port",
        type=int,
        help=f"Server port (default: {PORT_DEFAULT} or LLAMA_PORT from sysconfig)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=TIMEOUT_DEFAULT,
        help=f"HTTP timeout in seconds (default: {TIMEOUT_DEFAULT:g})",
    )
    return parser.parse_args(argv)


def read_env_file(path):
    """Read a ``KEY=value`` file (like /etc/sysconfig/<svc>) into a dict."""
    values = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"')
    except OSError:
        return None
    return values


def get_api_key():
    """Read the API key from the standard location."""
    try:
        with open(API_KEY_PATH, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def get_base_url(args):
    """Resolve the server base URL from CLI args, sysconfig, or defaults."""
    sysconfig = read_env_file(SERVICES_CONFIG_PATH)
    host = args.host or (sysconfig.get("LLAMA_HOST") if sysconfig else None) or HOST_DEFAULT
    port = args.port
    if port is None:
        raw = sysconfig.get("LLAMA_PORT") if sysconfig else None
        port = int(raw) if raw and raw.isdigit() else PORT_DEFAULT
    return f"http://{host}:{port}"


def load_presets(path):
    """Return (names, defaults) protecting the models defined in a models.ini.

    ``names`` holds every model section name plus every alias it defines, so
    preset-managed models are never touched even though the delete API would
    refuse them anyway. ``defaults`` holds the section names whose ``alias``
    is ``default`` (plus their aliases) - the model the stack boots with.
    """
    names, defaults = set(), set()
    try:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str  # preserve original key case
        parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error) as exc:
        print(f"cleanup-models: could not read {path}: {exc}")
        return names, defaults

    for section in parser.sections():
        if section == "*":
            continue
        names.add(section)
        is_default = False
        if parser.has_option(section, "alias"):
            for alias in parser.get(section, "alias").split(","):
                alias = alias.strip()
                if not alias:
                    continue
                names.add(alias)
                if alias.lower() == "default":
                    is_default = True
        if is_default:
            defaults.add(section)
            if parser.has_option(section, "alias"):
                defaults.update(
                    a.strip() for a in parser.get(section, "alias").split(",") if a.strip()
                )
    return names, defaults


def fetch_models(base_url, api_key, timeout):
    """Return the router's model list (GET /models); raise on any failure."""
    req = urllib.request.Request(
        base_url + "/models",
        headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        doc = json.loads(resp.read().decode())
    data = doc.get("data")
    if not isinstance(data, list):
        raise ValueError("unexpected /models response (no data list)")
    return data


def classify(entry, preset_names, default_names):
    """Return (delete?, reason) for one /models entry.

    Order matters: in-use and default-model checks come first so the reported
    reason is always the strongest protection that applies.
    """
    model_id = entry.get("id") or ""
    status = ((entry.get("status") or {}).get("value") or "").lower()
    aliases = {str(a).lower() for a in entry.get("aliases") or []}

    if not model_id:
        return False, "entry has no id; skipping"
    if status in IN_USE_STATUSES:
        return False, f"currently {status} (in use)"
    if status in BUSY_STATUSES:
        return False, f"{status} (busy; not a settled cache entry)"
    if "default" in aliases:
        return False, "server reports the default alias"
    if model_id in default_names or (aliases & default_names):
        return False, "default model (alias=default in models.ini)"
    source = entry.get("source")
    if source is not None and source != "cache":
        return False, f"source={source!r} (preset; the delete API only removes cache models)"
    if model_id in preset_names or (aliases & preset_names):
        return False, "defined in models.ini (preset-managed)"
    if entry.get("can_remove") is False:
        return False, "server reports can_remove=false"
    return True, "cached, not loaded, not the default model"


def delete_model(base_url, api_key, model_id):
    """DELETE one model from the cache; return True on success."""
    # urlencode() percent-encodes '/' and ':' in model names; the server
    # decodes them back (verified against a nonexistent model).
    url = base_url + "/models?" + urllib.parse.urlencode({"model": model_id})
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(req, timeout=DELETE_TIMEOUT) as resp:
            result = json.loads(resp.read().decode())
        return bool(result.get("success"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        print(f"cleanup-models: DELETE {model_id}: HTTP {exc.code}: {detail}")
        return False
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"cleanup-models: DELETE {model_id}: {exc}")
        return False


def report_disk_cache():
    """List HF cache repo dirs when the API is unreachable (informational)."""
    cache = Path(HF_CACHE)
    if not cache.is_dir():
        print(f"cleanup-models: HF cache {HF_CACHE} is not readable either")
        return
    dirs = sorted(p.name for p in cache.glob("models--*") if p.is_dir())
    if not dirs:
        print(f"cleanup-models: no HF cache repos found under {cache}")
        return
    print(f"cleanup-models: repos on disk under {cache} (deletion needs the API):")
    for name in dirs:
        print(f"  {name}")


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    base_url = get_base_url(args)
    api_key = get_api_key()

    preset_path = MODELS_INI_PATH
    if not Path(preset_path).exists():
        preset_path = LEGACY_MODELS_INI_PATH
    preset_names, default_names = load_presets(preset_path)

    print(f"cleanup-models: server {base_url}, preset {preset_path}")
    if preset_names:
        print(f"cleanup-models: preset-managed names: {', '.join(sorted(preset_names))}")
    if default_names:
        print(f"cleanup-models: default model: {', '.join(sorted(default_names))}")

    try:
        entries = fetch_models(base_url, api_key, args.timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            print(f"cleanup-models: server at {base_url} rejected the API key (401)")
        else:
            print(f"cleanup-models: GET /models failed: HTTP {exc.code}")
        return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"cleanup-models: cannot reach the server at {base_url} ({exc})")
        print("cleanup-models: nothing can be deleted without the router API.")
        report_disk_cache()
        return 1

    candidates = []
    for entry in entries:
        delete, reason = classify(entry, preset_names, default_names)
        model_id = entry.get("id") or "<no id>"
        status = ((entry.get("status") or {}).get("value") or "?")
        if delete:
            candidates.append(model_id)
            print(f"cleanup-models: DELETE {model_id} (status={status}) - {reason}")
        else:
            print(f"cleanup-models: keep   {model_id} (status={status}) - {reason}")

    if not candidates:
        print("cleanup-models: nothing to delete")
        return 0

    if not args.apply:
        print(
            f"cleanup-models: dry run - {len(candidates)} model(s) would be "
            "deleted; re-run with --apply to delete them"
        )
        return 0

    # Apply: re-check each candidate right before deleting so a model that
    # became loaded (or default) in the meantime is never touched.
    failed = 0
    for model_id in candidates:
        try:
            fresh = fetch_models(base_url, api_key, args.timeout)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"cleanup-models: cannot re-check {model_id} before delete ({exc}); skipping")
            failed += 1
            continue
        entry = next((e for e in fresh if e.get("id") == model_id), None)
        if entry is None:
            print(f"cleanup-models: {model_id} vanished from the listing; skipping")
            continue
        delete, reason = classify(entry, preset_names, default_names)
        if not delete:
            print(f"cleanup-models: keep   {model_id} - state changed, now protected: {reason}")
            continue
        if delete_model(base_url, api_key, model_id):
            print(f"cleanup-models: deleted {model_id}")
        else:
            failed += 1

    if failed:
        print(f"cleanup-models: {failed} delete(s) failed", file=sys.stderr)
        return 1
    print(f"cleanup-models: deleted {len(candidates)} model(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())