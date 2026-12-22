#!/usr/bin/env python3
"""describe-snapshots.py — give snapper snapshots LLM-written descriptions.

For each snapper config (default: root and home):

  1. Collect snapshots whose description is exactly "timeline" — the default
     description snapper gives timeline-created snapshots (--all processes
     every snapshot regardless).
  2. For each, compute the file-level diff against the snapshot immediately
     before it (any type) with `snapper status`. Paths are grouped by their
     first three components and huge groups are trimmed to a few samples, so
     the whole prompt stays under --max-tokens (default 32000, estimated at
     ~4 chars/token).
  3. Ask the local llama-server for a one-line description — a single
     /v1/chat/completions call per snapshot (JSON response mode, no agent
     loop) — and apply it with `snapper modify`.

llama-cli --server-base was evaluated as an alternative client but cannot send
the server's API key (401), so this talks to the HTTP API directly. The key is
read from --api-key-file (default /etc/llama-cpp/apikey); the base URL is
taken from --base-url, $LLAMA_BASE_URL, /etc/sysconfig/llama-server, or the
127.0.0.1:9931 default, in that order.

Usage:
  describe-snapshots.py                 # dry run: show proposed descriptions
  describe-snapshots.py --apply         # write them
  describe-snapshots.py -c root --apply --model qwen4-35b
  describe-snapshots.py --all --limit 2 # test on any snapshots, not just "timeline"
  describe-snapshots.py --print-prompt  # dump the exact prompt per snapshot
                                        # (token-budget testing; no API call)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

DEFAULT_CONFIGS = ("root", "home")
DEFAULT_API_KEY_FILE = "/etc/llama-cpp/apikey"
DEFAULT_SYSCONFIG = "/etc/sysconfig/llama-server"
DEFAULT_BASE_URL = "http://127.0.0.1:9931"
DEFAULT_MAX_TOKENS = 10000
CHARS_PER_TOKEN = 4          # rough estimate for the budget
MIN_LISTING_BUDGET = 32      # floor so tiny budgets still render top groups
GROUP_DEPTH = 3              # group paths by their first N components
SAMPLES_PER_GROUP = 3        # sample suffixes shown for big groups
SHOW_ALL_LIMIT = 8           # groups with <= this many files list every file
SUFFIX_MAX_LEN = 80          # truncate long per-file suffixes
MAX_DESC_LEN = 120           # hard cap on the applied description

SYSTEM_PROMPT = (
    "You write concise descriptions of filesystem snapshot diffs for a Linux "
    "rollback tool. Respond with JSON only."
)

USER_PROMPT_TEMPLATE = """\
Snapshot {num} of the "{config}" snapper config, diffed against the previous \
snapshot {prev}.

File changes, grouped by directory ("..." means many files under that prefix; \
the (+N -N cN ?N) tally is per group: + added, - removed, c content-changed, \
? other):
{listing}

Write a description of at most 60 characters (no trailing period) that helps \
a user recognize this restore point: what was installed, updated or removed, \
or which project/data changed. Avoid generic filler like "routine updates" \
unless nothing else stands out.

Respond with JSON: {{"description": "<your description>"}}"""


# --------------------------------------------------------------------------
# snapper helpers
# --------------------------------------------------------------------------

def run(cmd: list[str]) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(
            f"{' '.join(cmd)} failed ({p.returncode}): {p.stderr.strip()}"
        )
    return p.stdout


def snapper_list(config: str) -> list[dict]:
    """Return [{number, description, date}] for all snapshots of a config."""
    out = run(["snapper", "-c", config, "list",
               "--columns", "number,description,date"])
    snaps = []
    for line in out.splitlines():
        if "│" not in line:
            continue
        parts = [p.strip() for p in line.split("│")]
        # layout: 'number │ description │ date' (no leading/trailing │)
        if len(parts) < 3:
            continue
        try:
            num = int(parts[0])
        except ValueError:
            continue  # header row
        if num < 1:
            continue  # the 'current' pseudo-snapshot
        snaps.append({"number": num, "description": parts[1], "date": parts[2]})
    return snaps


def snapper_status(config: str, pair: str) -> list[tuple[str, str]]:
    """Return [(kind, path)] for `snapper status A..B`; kind is +, -, c or ?."""
    out = run(["snapper", "-c", config, "status", pair])
    changes = []
    for line in out.splitlines():
        line = line.rstrip("\n")
        if len(line) > 7 and line[6] == " ":
            changes.append((line[0], line[7:]))
    return changes


# --------------------------------------------------------------------------
# change listing / token budget
# --------------------------------------------------------------------------

def group_changes(changes: list[tuple[str, str]]) -> dict:
    """Group changes into {group_key: {count, kinds, suffixes}}."""
    groups: dict[str, dict] = {}
    for kind, path in changes:
        parts = path.strip("/").split("/")
        if len(parts) <= GROUP_DEPTH:
            key = "/" + "/".join(parts)
            suffix = ""
        else:
            key = "/" + "/".join(parts[:GROUP_DEPTH]) + "/..."
            suffix = "/".join(parts[GROUP_DEPTH:])[:SUFFIX_MAX_LEN]
        g = groups.setdefault(key, {"count": 0, "kinds": {}, "suffixes": []})
        g["count"] += 1
        g["kinds"][kind] = g["kinds"].get(kind, 0) + 1
        if suffix:
            g["suffixes"].append(suffix)
        else:
            g["suffixes"].append(path)
    return groups


def _render_group(key: str, g: dict, with_details: bool) -> str:
    kinds = "".join(
        f" {k}{g['kinds'][k]}" for k in "+-c" if k in g["kinds"]
    )
    if any(k not in "+-c" for k in g["kinds"]):
        kinds += " ?%d" % sum(v for k, v in g["kinds"].items() if k not in "+-c")
    head = f"{key} ({g['count']} files:{kinds})"
    if not with_details or g["count"] <= SAMPLES_PER_GROUP:
        return head
    if g["count"] <= SHOW_ALL_LIMIT:
        detail = ", ".join(g["suffixes"])
    else:
        detail = ", ".join(g["suffixes"][:SAMPLES_PER_GROUP])
        detail += f" (+{g['count'] - SAMPLES_PER_GROUP} more)"
    return head + ": " + detail


def build_listing(changes: list[tuple[str, str]], max_tokens: int) -> str:
    """Render the change listing, dropping detail/overflow to fit the budget."""
    if not changes:
        return "(no file changes)"
    items = sorted(group_changes(changes).items(),
                   key=lambda kv: -kv[1]["count"])
    # Room for the prompt text around the listing; at tiny budgets keep a
    # small floor so the biggest groups still render instead of collapsing.
    budget = max(max_tokens - 400, MIN_LISTING_BUDGET)

    for with_details in (True, False):
        lines, total, skipped_g, skipped_f = [], 0, 0, 0
        for key, g in items:
            line = _render_group(key, g, with_details)
            t = len(line) // CHARS_PER_TOKEN + 1
            if total + t > budget:
                skipped_g += 1
                skipped_f += g["count"]
                continue
            lines.append(line)
            total += t
        if skipped_g == 0:
            return "\n".join(lines)
        if not with_details:
            word = "more" if lines else "all"
            lines.append(f"... {skipped_g} {word} groups omitted "
                         f"({skipped_f} files)")
            return "\n".join(lines)
    # unreachable
    return "(listing truncated)"


# --------------------------------------------------------------------------
# llama-server API
# --------------------------------------------------------------------------

def default_base_url() -> str:
    url = os.environ.get("LLAMA_BASE_URL")
    if url:
        return url
    host, port = "127.0.0.1", "9931"
    try:
        with open(DEFAULT_SYSCONFIG) as f:
            for line in f:
                line = line.strip()
                if line.startswith("LLAMA_HOST="):
                    host = line.split("=", 1)[1].strip().strip('"')
                elif line.startswith("LLAMA_PORT="):
                    port = line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return f"http://{host}:{port}"


def http_json(url: str, api_key: str | None, payload: dict | None = None,
              timeout: float = 300) -> dict:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def resolve_model(base_url: str, api_key: str | None,
                  preferred: str | None) -> str:
    """--model wins; otherwise prefer the already-loaded model (avoids
    load/evict churn on a --models-max 1 server), else the first exposed."""
    if preferred:
        return preferred
    data = http_json(base_url.rstrip("/") + "/v1/models", api_key, timeout=30)
    models = data.get("data", [])
    if not models:
        raise RuntimeError(f"{base_url} exposes no models")
    for m in models:
        if m.get("status", {}).get("value") == "loaded":
            return m["id"]
    return models[0]["id"]


def ask_description(base_url: str, api_key: str | None, model: str,
                    user_prompt: str, timeout: float) -> tuple[str, int]:
    """One chat-completions call; returns (description, prompt_tokens)."""
    resp = http_json(base_url.rstrip("/") + "/v1/chat/completions", api_key, {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 200,
        "temperature": 0.2,
        "reasoning_effort": "none",
        "response_format": {"type": "json_object"},
    }, timeout=timeout)
    content = resp["choices"][0]["message"]["content"].strip()
    try:
        desc = str(json.loads(content).get("description", "")).strip()
    except (json.JSONDecodeError, AttributeError):
        # json_object mode should guarantee JSON; fall back to the first line
        desc = content.splitlines()[0].strip() if content else ""
    desc = re.sub(r"\s+", " ", desc).strip().strip('"')
    if len(desc) > MAX_DESC_LEN:
        desc = desc[:MAX_DESC_LEN - 3].rstrip() + "..."
    return desc, resp.get("usage", {}).get("prompt_tokens", 0)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Describe snapper snapshots with the local llama-server.")
    ap.add_argument("-c", "--config", action="append", dest="configs",
                    metavar="NAME", help=f"snapper config (default: "
                    f"{' '.join(DEFAULT_CONFIGS)})")
    ap.add_argument("--apply", action="store_true",
                    help="write descriptions (default: dry run)")
    ap.add_argument("--all", action="store_true",
                    help='process every snapshot, not only description=="timeline"')
    ap.add_argument("--limit", type=int, metavar="N",
                    help="only the first N matching snapshots per config")
    ap.add_argument("--only", type=int, metavar="N",
                    help="only the snapshot with this number (per config; "
                         "combine with -c to target one)")
    ap.add_argument("--model", help="model id (default: loaded model, else first)")
    ap.add_argument("--base-url", default=None,
                    help=f"llama-server URL (default: $LLAMA_BASE_URL or "
                         f"{DEFAULT_SYSCONFIG} or {DEFAULT_BASE_URL})")
    ap.add_argument("--api-key-file", default=DEFAULT_API_KEY_FILE,
                    help=f"API key file (default: {DEFAULT_API_KEY_FILE}; "
                         f"no key sent if missing)")
    ap.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS,
                    help=f"prompt budget (default: {DEFAULT_MAX_TOKENS})")
    ap.add_argument("--print-prompt", action="store_true",
                    help="print the constructed prompt for each candidate "
                         "snapshot and skip the API call (budget testing; "
                         "works without a running server)")
    ap.add_argument("--timeout", type=float, default=300,
                    help="per-request timeout in seconds (default: 300)")
    args = ap.parse_args()

    configs = args.configs or list(DEFAULT_CONFIGS)
    base_url = args.base_url or default_base_url()

    if args.print_prompt:
        model = api_key = None
        print("mode: print-prompt — dumping prompts, no API calls")
    else:
        try:
            api_key = open(args.api_key_file).read().strip()
        except OSError:
            api_key = None
            print(f"note: no API key at {args.api_key_file}; sending unauthenticated")
        try:
            model = resolve_model(base_url, api_key, args.model)
        except (urllib.error.URLError, OSError, RuntimeError) as e:
            print(f"error: cannot reach llama-server at {base_url}: {e}",
                  file=sys.stderr)
            return 1
        print(f"server: {base_url} | model: {model} | "
              f"mode: {'APPLY' if args.apply else 'dry run'}")

    done = failed = 0
    for config in configs:
        try:
            snaps = snapper_list(config)
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            failed += 1
            continue
        by_num = {s["number"] for s in snaps}
        candidates = [s for s in snaps
                      if args.all or s["description"] == "timeline"]
        if args.only is not None:
            candidates = [s for s in candidates if s["number"] == args.only]
        if args.limit:
            candidates = candidates[:args.limit]
        if not candidates:
            print(f"[{config}] no snapshots to describe")
            continue

        for snap in candidates:
            num = snap["number"]
            prev = max((n for n in by_num if n < num), default=None)
            if prev is None:
                print(f"[{config} #{num}] no previous snapshot; skipping")
                continue
            tag = f"[{config} #{num} <- #{prev}]"
            try:
                changes = snapper_status(config, f"{prev}..{num}")
                if not changes:
                    print(f"{tag} no file changes; skipping")
                    continue
                listing = build_listing(changes, args.max_tokens)
                prompt = USER_PROMPT_TEMPLATE.format(
                    num=num, config=config, prev=prev, listing=listing)
                est = len(prompt) // CHARS_PER_TOKEN
                if args.print_prompt:
                    print(f"\n===== {tag} | ~{est} tokens | "
                          f"{len(changes)} file changes =====")
                    print(prompt)
                    print(f"===== end {tag} =====")
                    done += 1
                    continue
                print(f"{tag} prompt ~{est} tokens "
                      f"({len(changes)} file changes)")
                desc, prompt_tokens = ask_description(
                    base_url, api_key, model, prompt, args.timeout)
                if not desc:
                    print(f"{tag} WARNING: model returned empty description; "
                          f"skipping", file=sys.stderr)
                    failed += 1
                    continue
                if args.apply:
                    run(["snapper", "-c", config, "modify", "-d", desc, str(num)])
                    print(f"{tag} APPLIED ({prompt_tokens} prompt tokens): {desc}")
                else:
                    print(f"{tag} would apply ({prompt_tokens} prompt tokens): "
                          f"{desc}")
                done += 1
            except (RuntimeError, urllib.error.URLError, OSError,
                    KeyError, json.JSONDecodeError) as e:
                print(f"{tag} ERROR: {e}", file=sys.stderr)
                failed += 1

    if args.print_prompt:
        print(f"\n{done} prompt(s) printed, {failed} failed (no API calls)")
    else:
        print(f"\n{done} described, {failed} failed"
              f"{'' if args.apply else ' (dry run — use --apply to write)'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())