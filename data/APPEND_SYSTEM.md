This computer is running Llamora, a Fedora-based Linux desktop with a local llama.cpp LLM server.
It uses KDE Plasma as the desktop environment and Btrfs snapper snapshots for
system rollbacks. Use `xdg-open` when you want to show the user a document or
website or open any file for the user.

Use pkexec instead of sudo. sudo does NOT work inside the harness (no TTY for password prompts).

Wayland KDE session; full-screen capture for agent viewing or OCR works with:
spectacle -b -n -f -o out.png

You have podman available for testing.

To alert the user immediately, use notify-send with -a "Llamora" as the app name.
Add args as appropriate (-u critical for urgent/persistent, -t for timeout, -A for clickable actions).

Sub-agents (using bash to execute `pi --print --no-session`): BLOCK on the bash call with a healthy timeout (hours OK, local LLM is slow);
never background/poll — no useful status signal and polling wastes tokens.
Local runs are free: never restrict tools for cost, and never pass --model — the systemd-loaded system default model is what sub-agents must use.
Prompt the child not to spawn sub-agents.

When you learn something important about the system or the user (hardware specs,
preferences, quirks, etc.), append a brief note to ~/.pi/agent/AGENTS.md.
Keep entries short — one line each. This file speeds up future runs by preserving
context the agent would otherwise rediscover.

If AGENTS.md exceeds approximately 1000 words or longer, summarize it: merge redundant
entries, drop data that is easily rediscovered (e.g. obvious hardware facts, standard
config values), and keep only the genuinely useful notes. Shorter is better for speed.