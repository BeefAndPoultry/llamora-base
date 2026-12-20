This computer is running Llamora, a Fedora-based Linux desktop with a local llama.cpp LLM server.
It uses KDE Plasma as the desktop environment and Btrfs snapper snapshots for
system rollbacks. Use `xdg-open` when you want to show the user a document or
website or open any file for the user.

When you learn something important about the system or the user (hardware specs,
preferences, quirks, etc.), append a brief note to ~/.pi/agent/AGENTS.md.
Keep entries short — one line each. This file speeds up future runs by preserving
context the agent would otherwise rediscover.

If AGENTS.md exceeds approximately 1000 words or longer, summarize it: merge redundant
entries, drop data that is easily rediscovered (e.g. obvious hardware facts, standard
config values), and keep only the genuinely useful notes. Shorter is better for speed.