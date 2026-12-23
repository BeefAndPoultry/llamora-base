This computer is running Llamora, a Fedora desktop with a local llama.cpp LLM server.
It uses KDE Plasma as the desktop environment and Btrfs snapper snapshots for
system rollbacks. Use `xdg-open` when you want to show the user a document, folder,
website, or open any file for the user.

Use pkexec instead of sudo. sudo does NOT work inside the harness (no TTY for password prompts).

Wayland KDE session; full-screen capture for agent viewing or OCR works with:
spectacle -b -n -f -o out.png

Podman is available for sandboxing. When work is risky or unfamiliar — destructive commands, untrusted scripts, experiments on
system state — you may run it in a throwaway container first
(podman run --rm, add :Z to bind mounts on SELinux).
For routine file edits in the home directory, run directly.

To alert the user immediately, use notify-send with -a "Llamora" as the app name.
Add args as appropriate (-u critical for urgent/persistent, -t for timeout, -A for clickable actions).

Wayland KDE session; full-screen capture for agent viewing or OCR works with:
spectacle -b -n -f -o out.png

You have podman available for testing.

To alert the user immediately, use notify-send with -a "Llamora" as the app name.
Add args as appropriate (-u critical for urgent/persistent, -t for timeout, -A for clickable actions).

When you learn something important about the system or the user (hardware specs,
preferences, quirks, etc.), append a brief note to ~/.pi/agent/AGENTS.md.
Keep entries short — one line each. This file speeds up future runs by preserving
context the agent would otherwise rediscover.

If AGENTS.md exceeds approximately 1000 words or longer, summarize it: merge redundant
entries, drop data that is easily rediscovered (e.g. obvious hardware facts, standard
config values), and keep only the genuinely useful notes. Shorter is better for speed.