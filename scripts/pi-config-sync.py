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
* the model id and context size come from ``/var/lib/llamora/models.ini``,
  the per-hardware preset written by ``llama-cpp-populate-models.py``.

It is deliberately defensive: any missing source file, missing pi install, or
parse problem degrades to safe defaults (or a no-op) and exits ``0`` so it can
safely run as an unattended login autostart entry that never blocks a session.
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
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
MODELS_INI_PATH = "/var/lib/llamora/models.ini"

# Templates shipped alongside the package; the RPM installs them to
# /etc/skel/.pi/agent/ (the skeleton home). pi-config-sync.py reads them from
# there and copies them into every user's ~/.pi/agent/ directory. They live in
# /etc/skel/ (not /root/) so new users get them from day one and a system
# admin's own customizations under /root are never propagated to regular users.
APPEND_SYSTEM_PATH = "/etc/skel/.pi/agent/APPEND_SYSTEM.md"
SKILLS_DIR_PATH = "/etc/skel/.pi/agent/skills"
EXTENSIONS_DIR_PATH = "/etc/skel/.pi/agent/extensions"

# Legacy delegate extension artifacts shipped by older llamora-base versions:
# first as a single extensions/delegate.ts file, then as an extensions/delegate/
# folder. The extension is now shipped as extensions/llamora-delegate/. Because
# _sync_tree only adds/overwrites and never deletes, the old copies would linger
# in the user's extensions dir and pi would keep loading them alongside the new
# one (two delegate tools); they are removed on every sync instead.
LEGACY_EXTENSION_PATHS = ("delegate.ts", "delegate")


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


def _merge_configs(existing, desired):
    """Recursively merge ``desired`` over ``existing`` (``existing`` untouched).

    Dicts are merged key-by-key so keys pi maintains at runtime — e.g.
    ``lastChangelogVersion``, ``extensionChangelogVersions`` — survive an
    update instead of being clobbered. Lists and scalars from ``desired``
    replace the existing value wholesale (pi's model lists are fully
    regenerated each sync anyway).
    """
    if not isinstance(existing, dict) or not isinstance(desired, dict):
        return desired
    merged = dict(existing)
    for key, value in desired.items():
        if key in merged:
            merged[key] = _merge_configs(merged[key], value)
        else:
            merged[key] = value
    return merged


def write_config(path, data):
    """Write ``data`` as JSON to ``path`` only if the merge changes anything.

    The existing file (if valid JSON) is merged under ``data`` first, so
    fields pi owns at runtime are preserved and only our managed keys are
    forced. The merged result is then compared structurally against the
    existing content, so a reordering or whitespace difference in an
    already-equivalent file does not trigger a needless write (and SSD
    churn). Anything that is not valid existing JSON (missing file, malformed
    JSON) falls through to a plain write of ``data``. Returns True when a
    write happened, False when the file already matched.
    """
    existing = None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            existing = json.load(handle)
    except (OSError, ValueError):
        existing = None

    if existing is not None:
        data = _merge_configs(existing, data)
        if existing == data:
            return False

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    return True


def compaction_tokens(context_window):
    """Return (reserve_tokens, keep_recent_tokens) scaled to the context window.

    The pi defaults (reserveTokens=keepRecentTokens=16384) are tuned for large
    context windows; on models with a small window they eat too much of the
    usable context. 16384 is exactly a quarter of the 65536-window default, so
    we scale proportionally (ctx // 4) for windows below that, capped at 16384
    and floored at 256 so tiny windows still leave room for a compaction round
    without exceeding the window itself. For context_window >= 65536 the
    values are unchanged (16384).
    """
    scaled = max(256, min(16384, context_window // 4))
    return scaled, scaled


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
    reserve_tokens, keep_recent_tokens = compaction_tokens(context_window)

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
        # NOTE: no lastChangelogVersion / extensionChangelogVersions here —
        # pi maintains those at runtime and write_config merges over the
        # existing file, so they are preserved instead of being clobbered
        # (or pinned to a stale value) on every sync.
        "httpIdleTimeoutMs": 0,
        "extensions": ["+builtin:llama.cpp"],
        "defaultTools": ["+grep", "+find", "+ls", "+tuck_recall", "+delegate"],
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
            "reserveTokens": reserve_tokens,
            "keepRecentTokens": keep_recent_tokens, # default is 20,000 but that compacted too often, except we're using pi-tuck now
        },
        "radiusIntroShown": True, # hide the advertisement
        "packages": [
            "npm:pi-tuck",
            "npm:@narumitw/pi-caffeinate",
            #"npm:@bacnh85/pi-selfskills",
        ],
    }

    tuck = {
        "footer": False,
        "modelCheck": False,
    }

    caffeinate = {
        "mode": "sleep",
        "quiet": False,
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
    """Recursively copy ``src`` into ``dst``, overwriting files that differ.

    Missing files are created. Existing files are overwritten only if their
    contents differ from the source (byte-for-byte comparison); files that
    already match are left untouched. Returns True when at least one file was
    created or overwritten, False when everything already matched.
    """
    changed = False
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
                    changed = True
            elif not os.path.lexists(d):
                os.makedirs(os.path.dirname(d), exist_ok=True)
                try:
                    os.link(s, d)
                except OSError:
                    # Cross-device or otherwise non-linkable; fall back to copy.
                    import shutil
                    shutil.copy2(s, d)
                changed = True
            else:
                # Destination exists — compare contents and overwrite if different.
                try:
                    with open(s, "rb") as fsrc, open(d, "rb") as fdst:
                        if fsrc.read() == fdst.read():
                            continue  # Already matches, skip
                except OSError:
                    pass  # Can't read; fall through to overwrite
                os.makedirs(os.path.dirname(d), exist_ok=True)
                import shutil
                shutil.copy2(s, d)
                changed = True
        except OSError:
            # Best-effort: one unreadable/failed entry must not abort the rest.
            continue
    return changed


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

    Missing files are added, and existing files whose contents differ from the
    packaged version are overwritten so template changes propagate on upgrade
    (a local edit to a packaged file is replaced); files that already match are
    left untouched. Returns True when at least one file was created or
    overwritten. Never fails — any error is swallowed so sync_home stays
    resilient.
    """
    dst = os.path.join(agent_dir, "skills")
    try:
        os.makedirs(dst, exist_ok=True)
        return _sync_tree(SKILLS_DIR_PATH, dst)
    except OSError:
        return False


def _remove_legacy_extensions(dst):
    """Remove legacy delegate extension artifacts from ``dst``.

    Deletes ``dst/delegate.ts`` and the ``dst/delegate/`` folder left behind by
    older llamora-base releases (the extension is now ``llamora-delegate``).
    Best-effort: missing entries are skipped and errors are swallowed, so sync
    stays resilient. Returns True when at least one entry was removed.
    """
    removed = False
    for name in LEGACY_EXTENSION_PATHS:
        path = os.path.join(dst, name)
        try:
            if os.path.islink(path):
                # Symlinks (including dangling ones) are removed, never followed.
                os.remove(path)
                removed = True
            elif os.path.isdir(path):
                import shutil
                shutil.rmtree(path)
                removed = True
            elif os.path.lexists(path):
                os.remove(path)
                removed = True
        except OSError:
            pass
    return removed


def _sync_user_extensions(agent_dir):
    """Copy the packaged extensions from EXTENSIONS_DIR_PATH into the user's
    extensions dir.

    Same policy as skills: missing files are added, and existing files whose
    contents differ from the packaged version are overwritten so template
    changes propagate on upgrade (a local edit to a packaged file is replaced);
    files that already match are left untouched. Legacy delegate extension
    artifacts from older llamora-base versions (``delegate.ts``, ``delegate/``)
    are removed first — _sync_tree never deletes, and pi would otherwise keep
    loading the stale copies next to ``llamora-delegate``. Returns True when at
    least one file was created or overwritten or a legacy entry was removed.
    Never fails — any error is swallowed so sync_home stays resilient.
    """
    dst = os.path.join(agent_dir, "extensions")
    try:
        os.makedirs(dst, exist_ok=True)
        removed = _remove_legacy_extensions(dst)
        return _sync_tree(EXTENSIONS_DIR_PATH, dst) or removed
    except OSError:
        return False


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
    # user's skills dir. Missing files are added and existing files that differ
    # from the packaged version are overwritten (so template changes propagate
    # on upgrade); files that already match are left untouched.
    try:
        if _sync_user_skills(agent_dir):
            wrote += 1
    except Exception as exc:
        print(f"pi-config-sync: warning: _sync_user_skills({agent_dir!r}) failed: {exc}")

    # Copy the packaged extensions (from /etc/skel/.pi/agent/extensions) into
    # the user's extensions dir. Missing files are added and existing files
    # that differ from the packaged version are overwritten (so template
    # changes propagate on upgrade); files that already match are left alone.
    try:
        if _sync_user_extensions(agent_dir):
            wrote += 1
    except Exception as exc:
        print(f"pi-config-sync: warning: _sync_user_extensions({agent_dir!r}) failed: {exc}")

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

    print(f"pi-config-sync: wrote {wrote} of {len(configs) + 3} file(s) to {agent_dir}")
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
