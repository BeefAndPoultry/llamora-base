#!/usr/bin/env python3
"""Install the KDE-AI-Chat plasma applet widget.

Called by llamora-postinstall.sh on every package install/update.

This script:
  1. Ensures the KDE-AI-Chat widget source repo is cloned/updated.
  2. Installs the widget by copying files directly to /usr/share/plasma/plasmoids/.

The widget is auto-added to the bottom panel (and configured with usePi=true)
by the Plasma updates script at scripts/llamora-add-pi-widget.js, which runs
on every user login.
"""
import os
import shutil
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# Widget installation paths
KDE_AICHAT_REPO_DIR = "/tmp/KDE-AI-Chat"
KDE_AICHAT_WIDGET_DIR = "org.kde.plasma.kdeaichat"
KDE_AICHAT_WIDGET_ID = "org.kde.plasma.kdeaichat"
KDE_AICHAT_INSTALL_DIR = f"/usr/share/plasma/plasmoids/{KDE_AICHAT_WIDGET_ID}"

LOG_PREFIX = "[kde-aichat-install]"


def log(msg, err=False):
    print(f"{LOG_PREFIX} {msg}", file=sys.stderr if err else sys.stdout)


def run(cmd, **kwargs):
    """Run a subprocess command, returning (success, stdout+stderr)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
        return result.returncode == 0, result.stdout + result.stderr
    except FileNotFoundError:
        return False, f"command not found: {cmd[0]}"
    except Exception as e:
        return False, str(e)


def kde_aichat_ensure_repo():
    """Clone (or update) the KDE-AI-Chat widget source repository."""
    if os.path.isdir(KDE_AICHAT_REPO_DIR):
        log(f"KDE-AI-Chat repo already present at {KDE_AICHAT_REPO_DIR}; updating...")
        success, _ = run(["git", "-C", KDE_AICHAT_REPO_DIR, "fetch", "origin"])
        if success:
            success, _ = run(["git", "-C", KDE_AICHAT_REPO_DIR, "checkout", "-q", "main"])
            if success:
                log("KDE-AI-Chat repo updated to latest main.")
                return True
        log("KDE-AI-Chat repo fetch/checkout failed; continuing with existing source.", err=True)
        return True  # Continue with existing source, don't fail
    else:
        log(f"Cloning KDE-AI-Chat repo to {KDE_AICHAT_REPO_DIR}...")
        success, output = run(["git", "clone", "--depth", "1",
                               "https://github.com/racstan/KDE-AI-Chat.git",
                               KDE_AICHAT_REPO_DIR])
        if success:
            log("KDE-AI-Chat repo cloned successfully.")
            return True
        log(f"Failed to clone KDE-AI-Chat repo: {output}", err=True)
        return False


def kde_aichat_install_widget():
    """Install the KDE-AI-Chat widget by copying files directly."""
    if not os.path.isdir(KDE_AICHAT_REPO_DIR):
        log(f"KDE-AI-Chat repo not found at {KDE_AICHAT_REPO_DIR}; skipping widget install.", err=True)
        return False
    # Remove any previously installed widget directory.
    if os.path.isdir(KDE_AICHAT_INSTALL_DIR):
        log(f"Removing existing widget install at {KDE_AICHAT_INSTALL_DIR}")
        shutil.rmtree(KDE_AICHAT_INSTALL_DIR)
    # Ensure parent dir exists.
    os.makedirs(os.path.dirname(KDE_AICHAT_INSTALL_DIR), exist_ok=True)
    # Copy the widget package contents (metadata.json, contents/, translate/).
    widget_pkg_dir = os.path.join(KDE_AICHAT_REPO_DIR, KDE_AICHAT_WIDGET_DIR)
    if not os.path.isdir(widget_pkg_dir):
        log(f"Widget directory not found at {widget_pkg_dir}; skipping widget install.", err=True)
        return False
    shutil.copytree(widget_pkg_dir, KDE_AICHAT_INSTALL_DIR)
    # Clean up the temporary clone.
    if os.path.isdir(KDE_AICHAT_REPO_DIR):
        shutil.rmtree(KDE_AICHAT_REPO_DIR)
        log(f"Cleaned up temporary repo at {KDE_AICHAT_REPO_DIR}")
    log(f"KDE-AI-Chat widget installed at {KDE_AICHAT_INSTALL_DIR} ({KDE_AICHAT_WIDGET_ID}).")
    return True


def main():
    log("Starting KDE-AI-Chat widget installation")

    # Step 1: Ensure the repo is cloned/updated
    if not kde_aichat_ensure_repo():
        log("KDE-AI-Chat repo setup skipped; continuing.", err=True)

    # Step 2: Install the widget
    if not kde_aichat_install_widget():
        log("KDE-AI-Chat widget install skipped; continuing.", err=True)

    log("KDE-AI-Chat widget installation complete")


if __name__ == "__main__":
    main()