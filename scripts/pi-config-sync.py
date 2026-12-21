#!/usr/bin/env python3
"""Reconcile a user's pi agent configuration with the live local LLM stack.

pi (``@earendil-works/pi-coding-agent``) talks to the bundled llama.cpp server
as an OpenAI-compatible client. Its configuration lives under
``~/.pi/agent/`` and is three small JSON files:

* ``auth.json``   - the API key and base URL used to reach the local server.
* ``models.json`` - the provider/model catalog plus the context window.
* ``settings.json`` - defaults (provider, model, thinking level) pi boots with.

Rather than shipping one static copy for every user, this script regenerates all
three from *live* sources at boot (as root, so every existing home is covered)
and again on each login (so a rotated API key or a freshly chosen model preset
is picked up):

* the API key comes from ``/etc/llama-cpp/apikey`` (generated at first boot);
* the host/port come from ``/etc/sysconfig/llama-server``;
* the model id and context size come from ``/var/lib/llama-cpp/models.ini``,
  the per-hardware preset written by ``llama-cpp-populate-models.py``.

It is deliberately defensive: any missing source file, missing pi install, or
parse problem degrades to safe defaults (or a no-op) and exits ``0`` so it can
safely run as an unattended login autostart entry that never blocks a session.

The same per-home reconciliation also configures **autocomplete-rs** (LLM-powered
bash completion, a Rust port of autocomplete-sh with the same config format and
CLI): it copies the packaged binary into ``~/.local/bin/autocomplete``, points
``~/.autocomplete/config`` at the live llama-server, and enables it from
``~/.bashrc`` — refreshed on every install and every login, while preserving any
config keys the user has set themselves.
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import shutil
import stat
import sys
import pwd

DEFAULT_MODEL_ID = "default"
DEFAULT_CONTEXT_WINDOW = 65536
DEFAULT_THINKING_LEVEL = "high"
PROVIDER = "llama.cpp"
HOST_DEFAULT = "127.0.0.1"
PORT_DEFAULT = 9931

API_KEY_PATH = "/etc/llama-cpp/apikey"
SERVICES_CONFIG_PATH = "/etc/sysconfig/llama-server"
MODELS_INI_PATH = "/var/lib/llama-cpp/models.ini"

# Templates shipped alongside the package; the RPM installs them to
# /etc/skel/.pi/agent/ (the skeleton home). pi-config-sync.py reads them from
# there and copies them into every user's ~/.pi/agent/ directory. They live in
# /etc/skel/ (not /root/) so new users get them from day one and a system
# admin's own customizations under /root are never propagated to regular users.
APPEND_SYSTEM_PATH = "/etc/skel/.pi/agent/APPEND_SYSTEM.md"
SKILLS_DIR_PATH = "/etc/skel/.pi/agent/skills"

# autocomplete-rs (LLM-powered bash completion; a Rust port of autocomplete-sh
# with the same CLI and ~/.autocomplete/config format). The tool itself ships
# inside this package at /usr/libexec/llamora/autocomplete; sync_autocomplete()
# installs it per user the way upstream's installer does (~/.local/bin on PATH,
# ~/.autocomplete/config, a shell hook in ~/.bashrc), with the config pointing
# at the live local server.
AUTOCOMPLETE_SRC_PATH = "/usr/libexec/llamora/autocomplete"
ACRS_FALLBACK_MODEL = "qwen4-35b"  # when models.ini yields no usable preset
ACRS_TIMEOUT_SECONDS = 600
# Keys always refreshed from the live context (so a rotated API key or a new
# model preset propagates); everything else in the config is user property.
ACRS_MANAGED_KEYS = ("provider", "endpoint", "model", "openai_api_key")
# Keys seeded only when missing, so a user's own tuning survives re-syncs.
ACRS_SEEDED_KEYS = {
    "timeout": ACRS_TIMEOUT_SECONDS,
    # Llamora's PRETTY_NAME ("Llamora Linux 45 (KDE Plasma Desktop Edition)")
    # means nothing to an LLM; report the familiar upstream base instead.
    "os_name": "Fedora KDE",
}
ACRS_BASHRC_MARKER = "# Llamora: autocomplete-rs (managed block)"
ACRS_BASHRC_BLOCK = """\
# Llamora: autocomplete-rs (managed block)
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
if [ -x "$HOME/.local/bin/autocomplete" ]; then
    eval "$(autocomplete --shell-bash-hook)"
fi
# End Llamora autocomplete-rs block
"""


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--home",
        help="Target user home directory. Defaults to $HOME.",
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
    try:
        with open(API_KEY_PATH, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def parse_models_ini(path):
    """Return (model_id, context_size) for the active model preset.

    ``models.ini`` starts with a ``[*]`` global section followed by one or more
    model sections; the first non-``*`` section is the chosen preset. We read the
    section name (the pi model id) and its ``ctx-size`` (the context window).
    """
    model_id = None
    ctx_size = None
    try:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str  # preserve original key case
        parser.read(path, encoding="utf-8")
    except OSError as exc:  # file missing
        print(f"pi-config-sync: {path} not found ({exc})")
        return model_id, ctx_size
    except configparser.Error as exc:
        print(f"pi-config-sync: could not parse {path}: {exc}")
        return model_id, ctx_size

    sections = parser.sections()
    if not sections:
        return None, None

    active = None
    for section in sections:
        if section == "*":
            continue
        active = section
        if parser.has_option(section, "ctx-size"):
            try:
                ctx_size = int(parser.get(section, "ctx-size"))
                break
            except (TypeError, ValueError):
                pass

    return active, ctx_size


def load_context():
    """Gather the values pi needs, degrading to safe defaults when a source is absent."""
    sysconfig = read_env_file(SERVICES_CONFIG_PATH)
    host = sysconfig.get("LLAMA_HOST") if sysconfig else None
    port = sysconfig.get("LLAMA_PORT") if sysconfig else None

    model_id, ctx_size = parse_models_ini(MODELS_INI_PATH)

    return {
        "api_key": get_api_key(),
        "host": host or HOST_DEFAULT,
        "port": int(port) if port and port.isdigit() else PORT_DEFAULT,
        "model_id": model_id or DEFAULT_MODEL_ID,
        "context_window": ctx_size or DEFAULT_CONTEXT_WINDOW,
    }


def write_config(path, data):
    """Write ``data`` as JSON to ``path`` only if it differs from what's there.

    Compares the parsed dict against the new dict rather than the raw text, so a
    reordering or whitespace difference in an already-equivalent file does not
    trigger a needless write (and SSD churn). This only skips a write when the
    existing content is valid JSON and structurally identical; anything else
    (missing file, malformed JSON) falls through to a rewrite. Returns True when
    a write happened, False when the file already matched.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            if json.load(handle) == data:
                return False
    except (OSError, ValueError):
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    return True


def build_configs(ctx):
    base = f"http://{ctx['host']}:{ctx['port']}"
    #model_id = DEFAULT_MODEL_ID
    model_id = ctx["model_id"]
    context_window = ctx["context_window"]

    # Connection: the credential in auth.json (kept private) carries the API key
    # and LLAMA_BASE_URL. pi resolves that env var first, then normalizes it
    # (a trailing /v1 is stripped) and re-appends it for inference calls, so a
    # bare base here is correct and never doubles up into /v1/v1.
    auth = {
        PROVIDER: {
            "type": "api_key",
            "key": ctx["api_key"],
            "env": {
                "LLAMA_BASE_URL": base,
            },
        }
    }

    # Catalog: providers is keyed by provider id (an object, not a list), and
    # each provider's models is a list of model objects. Only the model id,
    # display name and the live context window matter here; pi fills the rest.
    modalities = ["text"] if model_id in ("lfm3-1.7b", "minicpm5-15b") else ["text", "image"] # TODO: smarter detection, why doesn't pi do this itself when it fills in models-store.json?
    models = {
        "providers": {
            PROVIDER: {
                "baseUrl": f"{base}/v1",
                "api": "openai-completions",
                "apiKey": "none", # this seems to make it use the api key from the auth.json file
                "models": [
                    {
                        "id": model_id,
                        "name": model_id,
                        "reasoning": True,
                        "contextWindow": context_window,
                        #"maxTokens": max(256, context_window // 16),
                        "input": modalities,
                    }
                ],
            }
        }
    }

    settings = {
        "lastChangelogVersion": "1.9.1",
        "httpIdleTimeoutMs": 0,
        "extensions": ["+builtin:llama.cpp"],
        "defaultTools": ["+grep", "+find", "+ls", "+tuck_recall", "+skill_manage"],
        "defaultProvider": PROVIDER,
        "defaultModel": model_id,
        "defaultThinkingLevel": DEFAULT_THINKING_LEVEL,
        "hideThinkingBlock": True, # maybe depending on computer speed
        "collapseChangelog": True,
        "images": {
            "autoResize": False # TODO: remove this when https://github.com/craft-ai-agents/craft-agents-oss/issues/979 is fixed, but pasting images still fails, maybe need to npm install -g @silvia-odwyer/photon-node@0.3.4
        },
        "compaction": {
            "enabled": True,
            "reserveTokens": 16384,
            "keepRecentTokens": 16384, # default is 20,000 but that compacted too often, except we're using pi-tuck now
        },
        "radiusIntroShown": True, # hide the advertisement
        "packages": [
            "npm:pi-tuck",
            "npm:@narumitw/pi-caffeinate",
            "npm:@bacnh85/pi-selfskills",
        ],
    }

    tuck = {
        "footer": False,
        "modelCheck": False,
    }

    caffeinate = {
        "mode": "sleep",
        "quiet": False,
        "updatedAt": 1796980034781
    }

    return {
        "auth.json": auth,
        "models.json": models,
        "settings.json": settings,
        "pi-tuck.json": tuck,
        "pi-caffeinate.json": caffeinate,
    }


def _home_owner(home):
    """Return the (uid, gid) that owns ``home``.

    Prefers the passwd entry for the home's basename (so ``/home/<name>`` and
    ``/root`` resolve to their users); falls back to the directory's current owner
    uid when there is no matching account (a home whose user was deleted).
    """
    try:
        name = os.path.basename(os.path.normpath(home))
        pw = pwd.getpwnam(name)
        return pw.pw_uid, pw.pw_gid
    except KeyError:
        pass
    try:
        uid = os.stat(home, follow_symlinks=False).st_uid
        return uid, uid
    except OSError:
        return None


def _chown_tree(path, uid, gid):
    """Best-effort recursive chown of ``path`` to (uid, gid); never raises.

    Walks without following symlinks (``os.walk(..., followlinks=False)``) and
    leaves symlinks themselves untouched, so no owned content is redirected into
    another user's target. Every real file and directory under ``path`` becomes
    owned by the target user.
    """
    try:
        for root, dirs, files in os.walk(path, followlinks=False):
            try:
                st = os.stat(root)
                if st.st_uid != uid or st.st_gid != gid:
                    os.chown(root, uid, gid)
            except OSError:
                pass
            for name in (*dirs, *files):
                full = os.path.join(root, name)
                try:
                    st = os.lstat(full)
                    if stat.S_ISLNK(st.st_mode):
                        continue
                    if st.st_uid != uid or st.st_gid != gid:
                        os.chown(full, uid, gid)
                except OSError:
                    pass
    except OSError:
        pass


def _read_append_system_template():
    """Return the APPEND_SYSTEM.md template content."""
    with open(APPEND_SYSTEM_PATH, encoding="utf-8") as handle:
        return handle.read()


def _sync_tree(src, dst):
    """Recursively copy ``src`` into ``dst``, skipping entries that already exist.

    Existing files are never overwritten, so a user's customizations survive
    subsequent syncs; only genuinely missing files are created. Returns True when
    at least one file was created, False when everything already existed.
    """
    created = False
    try:
        names = sorted(os.listdir(src))
    except OSError:
        return False
    for name in names:
        s = os.path.join(src, name)
        d = os.path.join(dst, name)
        try:
            if os.path.isdir(s) and not os.path.islink(s):
                os.makedirs(d, exist_ok=True)
                if _sync_tree(s, d):
                    created = True
            elif not os.path.lexists(d):
                os.makedirs(os.path.dirname(d), exist_ok=True)
                try:
                    os.link(s, d)
                except OSError:
                    # Cross-device or otherwise non-linkable; fall back to copy.
                    import shutil
                    shutil.copy2(s, d)
                created = True
        except OSError:
            # Best-effort: one unreadable/failed entry must not abort the rest.
            continue
    return created


def _write_append_system(agent_dir):
    """Create or update APPEND_SYSTEM.md in ``agent_dir``.

    If the file is missing, it is created from the installed template.
    If the file exists but its contents differ from the template, it is
    overwritten so that future releases pick up template changes. If the
    contents already match the template, nothing is written (no-op).

    Returns True when a file was written, False when it already existed
    with matching content or was missing-but-not-created.
    """
    path = os.path.join(agent_dir, "APPEND_SYSTEM.md")
    template = _read_append_system_template()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                existing = handle.read()
        except OSError:
            existing = None
        if existing == template:
            return False
    os.makedirs(agent_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(template)
    return True


def _write_agents(agent_dir):
    """Create an empty AGENTS.md in ``agent_dir`` if it is missing.

    Returns True when a file was written, False when it already existed.
    """
    path = os.path.join(agent_dir, "AGENTS.md")
    if os.path.exists(path):
        return False
    os.makedirs(agent_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("")
    return True


def _sync_user_skills(agent_dir):
    """Copy the packaged skills from SKILLS_DIR_PATH into the user's skills dir.

    Files that already exist in the user's tree are left untouched so local
    customizations survive; only missing files are added (a package upgrade that
    ships a brand-new skill propagates to existing users). Returns True when at
    least one file was created. Never fails — any error is swallowed so
    sync_home stays resilient.
    """
    dst = os.path.join(agent_dir, "skills")
    try:
        os.makedirs(dst, exist_ok=True)
        return _sync_tree(SKILLS_DIR_PATH, dst)
    except OSError:
        return False


def _acrs_same_file(a, b):
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read() == fb.read()


def _install_autocomplete_bin(home):
    """Copy the packaged autocomplete-rs binary to ~/.local/bin/autocomplete.

    Mirrors upstream's installer layout (the tool must be on PATH for both the
    bashrc hook and the ``autocomplete`` CLI). Re-copy only when the content
    differs, so a package upgrade propagates but an up-to-date user tree is not
    touched.
    """
    if not os.path.isfile(AUTOCOMPLETE_SRC_PATH):
        return
    dst = os.path.join(home, ".local", "bin", "autocomplete")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isfile(dst) and _acrs_same_file(AUTOCOMPLETE_SRC_PATH, dst):
        return
    shutil.copy2(AUTOCOMPLETE_SRC_PATH, dst)
    os.chmod(dst, 0o755)


def _merge_acrs_config(path, managed, seeded):
    """Merge managed/seeded keys into an autocomplete-rs config file.

    The config is a flat ``key: value`` file (written by the tool's
    ``build_config``). Managed keys are always rewritten; seeded keys are only
    written when absent; every other line — including comments and user-tuned
    keys — is preserved verbatim.
    """
    lines = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()

    positions = {}
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        positions[stripped.split(":", 1)[0].strip()] = i

    def put(key, value):
        text = f"{key}: {value}"
        if key in positions:
            lines[positions[key]] = text
        else:
            lines.append(text)
            positions[key] = len(lines) - 1

    for key, value in managed.items():
        put(key, value)
    for key, value in seeded.items():
        if key not in positions:
            put(key, value)

    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def _ensure_acrs_bashrc(home):
    """Append the marker-guarded autocomplete-rs block to ~/.bashrc (once).

    Uses an absolute-path executable check instead of upstream's
    ``command -v`` lookup so the hook works even when ~/.local/bin is not
    (yet) on PATH.
    """
    rc = os.path.join(home, ".bashrc")
    content = ""
    if os.path.isfile(rc):
        with open(rc, encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    if ACRS_BASHRC_MARKER in content:
        return
    separator = "" if not content or content.endswith("\n") else "\n"
    with open(rc, "a", encoding="utf-8") as fh:
        fh.write(separator + ACRS_BASHRC_BLOCK)


def sync_autocomplete(home, ctx):
    """Configure autocomplete-rs for one user home.

    Three idempotent steps: the CLI binary in ~/.local/bin, the merged config
    in ~/.autocomplete/config (managed keys always refreshed from ``ctx`` —
    provider/endpoint/model/api key — user keys preserved), and the managed
    ~/.bashrc block. Returns True on success; failures are reported but never
    raised, so sync_home stays resilient.
    """
    if not home or not os.path.isdir(home):
        return False

    try:
        _install_autocomplete_bin(home)

        cfg_dir = os.path.join(home, ".autocomplete")
        os.makedirs(os.path.join(cfg_dir, "cache"), exist_ok=True)
        model = ctx["model_id"]
        if model == DEFAULT_MODEL_ID:  # models.ini missing or unreadable
            model = ACRS_FALLBACK_MODEL
        managed = {
            "provider": "openai",
            "endpoint": f"http://{ctx['host']}:{ctx['port']}/v1/chat/completions",
            "model": model,
            "openai_api_key": ctx["api_key"],
        }
        seeded = dict(ACRS_SEEDED_KEYS)
        _merge_acrs_config(os.path.join(cfg_dir, "config"), managed, seeded)

        _ensure_acrs_bashrc(home)
    except OSError as exc:
        print(f"pi-config-sync: warning: autocomplete sync failed for {home!r}: {exc}")
        return False
    return True


def sync_home(home):
    if not home or not os.path.isdir(home):
        print(f"pi-config-sync: skipping, no such user home '{home}'")
        return False

    ctx = load_context()
    configs = build_configs(ctx)
    agent_dir = os.path.join(home, ".pi", "agent")

    wrote = 0
    for name, data in configs.items():
        try:
            if write_config(os.path.join(agent_dir, name), data):
                wrote += 1
        except Exception as exc:
            print(f"pi-config-sync: warning: write_config({name!r}) failed: {exc}")

    # APPEND_SYSTEM.md tells Pi to append these instructions to its system prompt.
    # Create it if missing so every Llamora user gets the basic stack info.
    try:
        if _write_append_system(agent_dir):
            wrote += 1
    except Exception as exc:
        print(f"pi-config-sync: warning: _write_append_system({agent_dir!r}) failed: {exc}")

    # AGENTS.md is the file the agent writes important system/user notes to.
    # Initialize it if missing so every Llamora user has the template from day one.
    try:
        if _write_agents(agent_dir):
            wrote += 1
    except Exception as exc:
        print(f"pi-config-sync: warning: _write_agents({agent_dir!r}) failed: {exc}")

    # Copy the packaged skills (from /etc/skel/.pi/agent/skills) into the
    # user's skills dir. Missing files are added (so upgrades propagate new
    # skills), existing files are never overwritten (so user customizations
    # survive).
    try:
        if _sync_user_skills(agent_dir):
            wrote += 1
    except Exception as exc:
        print(f"pi-config-sync: warning: _sync_user_skills({agent_dir!r}) failed: {exc}")

    # autocomplete-rs: binary + config + bashrc hook for this home (runs before
    # the chown below so files created as root here are handed back to the user).
    try:
        sync_autocomplete(home, ctx)
    except Exception as exc:
        print(f"pi-config-sync: warning: sync_autocomplete({home!r}) failed: {exc}")

    # Any file we (or a previous run) created as root under this home is owned by
    # root; hand the tree back to its user so it stays usable without sudo.
    try:
        owner = _home_owner(home)
    except Exception as exc:
        print(f"pi-config-sync: warning: _home_owner({home!r}) failed: {exc}")
        owner = None
    if owner is not None:
        try:
            _chown_tree(home, owner[0], owner[1])
        except Exception as exc:
            print(f"pi-config-sync: warning: _chown_tree({home!r}) failed: {exc}")

    print(f"pi-config-sync: wrote {wrote} of {len(configs) + 2} file(s) to {agent_dir}")
    return True


def enumerate_user_homes():
    """Home directories that should receive pi configuration.

    ``/root`` (the admin) and ``/home/*`` (local users). This is what the first
    boot step calls so every existing user gets working configs before they log
    in; subsequent logins are handled by the per-user autostart entry.

    Only real user accounts are returned. ``/home`` also contains non-account
    entries that must never receive agent configuration:

    * Hidden directories. Anaconda stages snapshot metadata under
      ``/home/.snapshots`` during installation, so an unfiltered ``listdir``
      wrote ``/home/.snapshots/.pi/agent`` into the btrfs snapshot tree.
    * Directories that are not the passwd home of an existing account. This
      excludes lost+found, mount points and any leftover staging directory.

    Entries are validated against ``/etc/passwd`` rather than by name pattern so
    the result stays correct for unusual home layouts.
    """
    homes = []
    if os.path.isdir("/root"):
        homes.append("/root")

    try:
        entries = os.listdir("/home")
    except OSError:
        return homes

    # Map each passwd home directory to its account. Comparing resolved absolute
    # paths avoids symlink and trailing-slash mismatches. Deliberately not
    # filtered on pw_shell: a nologin/service account that genuinely owns a home
    # directory is still a legitimate target, and the hidden-name check above
    # already excludes staging directories.
    account_homes = set()
    for entry in pwd.getpwall():
        home = entry.pw_dir
        if not home:
            continue
        try:
            account_homes.add(os.path.realpath(home))
        except OSError:
            continue

    for entry in sorted(entries):
        # Skip dotfiles/dotdirs (e.g. /home/.snapshots) outright.
        if entry.startswith("."):
            continue

        path = os.path.join("/home", entry)
        if not os.path.isdir(path):
            continue

        real = os.path.realpath(path)
        if real in account_homes:
            homes.append(path)

    return homes


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if args.home:
        try:
            sync_home(args.home)
        except Exception as exc:
            print(f"pi-config-sync: warning: sync_home({args.home!r}) failed: {exc}")
        return 0

    # No explicit target: follow $HOME for the current login, or enumerate every
    # user's home when running as root (the first-boot case).
    if os.geteuid() == 0:
        homes = enumerate_user_homes()
    else:
        home = os.environ.get("HOME")
        homes = [home] if home else []

    for home in homes:
        try:
            sync_home(home)
        except Exception as exc:
            print(f"pi-config-sync: warning: sync_home({home!r}) failed: {exc}")

    return 0 if homes else 1


if __name__ == "__main__":
    raise SystemExit(main())
