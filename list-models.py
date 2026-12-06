#!/usr/bin/env python3
"""list-models.py - fetch and parse the model list from a llama.cpp server.

Queries ``GET /models`` on a llama-server instance (default: the local
Llamora one) and prints a human-readable summary of every model: id,
load status, context length, modalities, and source. Use ``--json`` for
the raw parsed JSON.

With ``--delete MODEL_ID`` it can also remove a model from the server's cache
(``DELETE /models?model=...``). Only models with ``source: cache`` can be
deleted -- preset models are refused -- and the model must not be loaded.
``--delete-all`` deletes every cached model at once (loaded models are skipped
with a warning).

The base URL and API key are picked up from the Llamora defaults
(``/etc/sysconfig/llama-server`` and ``/etc/llama-cpp/apikey``) when those
files exist, and can always be overridden on the command line.

Usage:
    ./list-models.py                  # summarize local server's models
    ./list-models.py --json           # dump parsed JSON
    ./list-models.py --delete qwen4-35b   # remove a cached model (asks first)
    ./list-models.py --delete-all         # remove every cached model (asks first)
    ./list-models.py --host 10.0.0.5 --port 8080 --key-file /path/to/key
"""

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SYSCONFIG = "/etc/sysconfig/llama-server"
KEY_FILE = "/etc/llama-cpp/apikey"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = "9931"


def read_sysconfig_value(path, name, default):
    """Pull a quoted/unquoted KEY="value" (or KEY=value) from a sysconfig file."""
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                match = re.match(rf'^\s*{name}=(?:"([^"]*)"|(\S+))\s*$', line)
                if match:
                    return match.group(1) or match.group(2)
    except OSError:
        pass
    return default


def read_key_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def fetch_models(base_url, api_key):
    request = urllib.request.Request(base_url + "/models")
    if api_key:
        request.add_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def delete_model(base_url, api_key, model_id):
    """DELETE /models?model=<id>; returns the parsed JSON response."""
    url = base_url + "/models?" + urllib.parse.urlencode({"model": model_id})
    request = urllib.request.Request(url, method="DELETE")
    if api_key:
        request.add_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def summarize(doc):
    """Return a list of plain dicts describing each model entry."""
    entries = doc.get("data")
    if entries is None:
        # Older servers used a bare {"models": [...]} list.
        entries = doc.get("models", [])
    models = []
    for entry in entries:
        status = entry.get("status") or {}
        arch = entry.get("architecture") or {}
        models.append({
            "id": entry.get("id", "?"),
            "aliases": entry.get("aliases") or [],
            "status": status.get("value", "unknown"),
            "context_length": entry.get("context_length"),
            "input_modalities": arch.get("input_modalities") or [],
            "output_modalities": arch.get("output_modalities") or [],
            "source": entry.get("source", "?"),
        })
    return models


def print_table(models):
    if not models:
        print("No models reported by the server.")
        return
    id_width = max(len(m["id"]) for m in models)
    id_width = max(id_width, len("MODEL"))
    status_width = max(len(m["status"]) for m in models)
    status_width = max(status_width, len("STATUS"))
    header = (f"{'MODEL':<{id_width}}  {'STATUS':<{status_width}}  "
              f"{'CTX':>8}  SOURCE")
    print(header)
    print(f"{'-' * id_width}  {'-' * status_width}  {'-' * 8}  ------")
    for model in models:
        ctx = model["context_length"]
        ctx_str = str(ctx) if ctx is not None else "-"
        aliases = f" (aliases: {', '.join(model['aliases'])})" if model["aliases"] else ""
        print(f"{model['id']:<{id_width}}  {model['status']:<{status_width}}  "
              f"{ctx_str:>8}  {model['source']}{aliases}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default=None,
                        help=f"server host (default: {DEFAULT_HOST} or sysconfig)")
    parser.add_argument("--port", type=int, default=None,
                        help=f"server port (default: {DEFAULT_PORT} or sysconfig)")
    parser.add_argument("--key-file", default=KEY_FILE,
                        help=f"API key file (default: {KEY_FILE})")
    parser.add_argument("--no-auth", action="store_true",
                        help="do not send an Authorization header")
    parser.add_argument("--json", action="store_true",
                        help="print the parsed JSON document instead of a table")
    parser.add_argument("-d", "--delete", metavar="MODEL_ID",
                        help="delete a cached model (source 'cache' only) from "
                             "the server and exit")
    parser.add_argument("-D", "--delete-all", action="store_true",
                        help="delete every cached model (loaded models are "
                             "skipped) from the server and exit")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="with --delete/--delete-all, skip the confirmation "
                             "prompt")
    args = parser.parse_args()

    if args.delete and args.json:
        parser.error("--json cannot be combined with --delete")
    if args.delete and args.delete_all:
        parser.error("--delete cannot be combined with --delete-all")
    if args.delete_all and args.json:
        parser.error("--json cannot be combined with --delete-all")

    host = args.host or read_sysconfig_value(SYSCONFIG, "LLAMA_HOST", DEFAULT_HOST)
    port = args.port or read_sysconfig_value(SYSCONFIG, "LLAMA_PORT", str(DEFAULT_PORT))
    base_url = f"http://{host}:{port}"

    api_key = "" if args.no_auth else read_key_file(args.key_file)

    try:
        doc = fetch_models(base_url, api_key)
    except urllib.error.HTTPError as exc:
        print(f"error: HTTP {exc.code} from {base_url}/models", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        print(f"error: could not fetch {base_url}/models: {exc}", file=sys.stderr)
        return 1

    if args.delete:
        return handle_delete(doc, base_url, api_key, args.delete, args.yes)

    if args.delete_all:
        return handle_delete_all(doc, base_url, api_key, args.yes)

    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        print_table(summarize(doc))
    return 0


def handle_delete_all(doc, base_url, api_key, assume_yes):
    """Delete every cached (source 'cache') model; loaded ones are skipped."""
    models = summarize(doc)
    candidates = [m for m in models if m["source"] == "cache"]
    if not candidates:
        print("No cached models to delete (everything on the server is a "
              "preset).")
        return 0

    deletable = [m for m in candidates if m["status"] != "loaded"]
    skipped = [m for m in candidates if m["status"] == "loaded"]
    for model in skipped:
        print(f"skipping loaded model '{model['id']}'")
    if not deletable:
        print("Nothing deletable: every cached model is loaded.")
        return 1

    print(f"Will delete {len(deletable)} cached model(s):")
    for model in deletable:
        print(f"  - {model['id']}")
    if not assume_yes:
        try:
            answer = input("Proceed? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Aborted.")
            return 1

    failures = 0
    for model in deletable:
        try:
            response = delete_model(base_url, api_key, model["id"])
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            print(f"error: HTTP {exc.code} deleting '{model['id']}': "
                  f"{detail or exc.reason}", file=sys.stderr)
            failures += 1
            continue
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            print(f"error: could not delete '{model['id']}': {exc}",
                  file=sys.stderr)
            failures += 1
            continue
        if response.get("success"):
            print(f"Deleted '{model['id']}'.")
        else:
            print(f"error: server did not confirm deletion of "
                  f"'{model['id']}': {json.dumps(response)}", file=sys.stderr)
            failures += 1
    if failures:
        print(f"{failures} of {len(deletable)} deletion(s) failed.",
              file=sys.stderr)
        return 1
    return 0


def handle_delete(doc, base_url, api_key, model_id, assume_yes):
    """Validate and perform a cache deletion for ``model_id``."""
    models = summarize(doc)
    match = next((m for m in models if m["id"] == model_id), None)
    if match is None:
        print(f"error: no model with id '{model_id}' on the server", file=sys.stderr)
        print("known ids:", ", ".join(m["id"] for m in models) or "(none)",
              file=sys.stderr)
        return 1
    if match["status"] == "loaded":
        print(f"error: '{model_id}' is loaded; unload it before deleting "
              "(the server refuses to delete a running model)", file=sys.stderr)
        return 1
    if match["source"] != "cache":
        print(f"error: '{model_id}' has source '{match['source']}'; only "
              "cached models can be deleted (preset models cannot)",
              file=sys.stderr)
        return 1

    if not assume_yes:
        try:
            answer = input(f"Delete cached model '{model_id}'? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Aborted.")
            return 1

    try:
        response = delete_model(base_url, api_key, model_id)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        print(f"error: HTTP {exc.code} deleting '{model_id}': {detail or exc.reason}",
              file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        print(f"error: could not delete '{model_id}': {exc}", file=sys.stderr)
        return 1

    if response.get("success"):
        print(f"Deleted '{model_id}' from cache.")
        return 0
    print(f"error: server did not confirm deletion: {json.dumps(response)}",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())