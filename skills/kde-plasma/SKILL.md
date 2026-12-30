---
name: kde-plasma
description: Read and change KDE Plasma settings, config files, shortcuts, panels, widgets, KWin rules, displays, and KDE Connect devices from the terminal.
---

# KDE Plasma 6 Administration

Use this skill when inspecting or changing KDE Plasma 6 configuration, KWin window rules, global shortcuts, panels, widgets, displays, Plasma background services, or KDE Connect device actions (`kdeconnect-cli`).

## Configuration Paths

User overrides live under `$XDG_CONFIG_HOME` (`~/.config/`). System defaults come from `$XDG_CONFIG_DIRS` (such as `/etc/xdg` and `/usr/share/kde-settings/kde-profile/default/xdg`). Per-app GUI layout XML files live under `~/.local/share/kxmlgui5/`.

- `~/.config/kdeglobals`: Shared theme, color scheme, font, icon theme, widget style, and animation speed settings.
- `~/.config/plasma-org.kde.plasma.desktop-appletsrc`: Panel layouts, desktop containments, widgets (plasmoids), and per-applet configuration.
- `~/.config/plasmashellrc`: General Plasma shell preferences and panel sizing metadata.
- `~/.config/kwinrc`: KWin window behavior, compositor settings, desktop effects, screen edges, and Night Light.
- `~/.config/kwinrulesrc`: Custom per-window and per-application KWin rules.
- `~/.config/kglobalshortcutsrc`: System-wide and component keyboard shortcuts.
- `~/.config/kcminputrc`: Mouse, keyboard repeat, and Wayland touchpad settings.
- `~/.config/kscreenlockerrc`: Screen locking timeout and appearance settings.
- `~/.config/powerdevilrc`: Power management, dimming, suspend, and battery profiles.
- `~/.config/baloofilerc`: Baloo desktop file indexing rules and excluded folders.
- `~/.local/share/plasma/plasmoids/`: User-installed Plasma widgets.
- `/usr/share/plasma/plasmoids/`: System-wide Plasma widgets (RPM-packaged).

## Reading and Writing Config Values

Prefer `kreadconfig6` and `kwriteconfig6` over editing INI files with `sed` or `awk` so KConfig escaping and group syntax stay intact.

```bash
# Read a key inside a group
kreadconfig6 --file kdeglobals --group KDE --key AnimationDurationFactor

# Write a key inside a group
kwriteconfig6 --file kdeglobals --group KDE --key AnimationDurationFactor 0.5

# Read or write a nested group by repeating --group
kreadconfig6 --file kwinrc --group Effect-overview --group TouchEdges --key Top

# Target top-level keys outside any named group
kwriteconfig6 --file kdeglobals --group "<default>" --key SingleClick false

# Delete a key
kwriteconfig6 --file kdeglobals --group KDE --key AnimationDurationFactor --delete
```

## Applying Changes and Controlling Services

On Fedora, check which D-Bus CLI binary is present (`qdbus-qt6`, `qdbus6`, or `qdbus`) before calling Plasma D-Bus methods.

```bash
QDBUS="\$(command -v qdbus-qt6 || command -v qdbus6 || command -v qdbus)"

# Reload KWin after editing kwinrc or kwinrulesrc
"\$QDBUS" org.kde.KWin /KWin reconfigure

# Refresh Plasma shell after layout or theme changes
"\$QDBUS" org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.refreshCurrentShell

# Evaluate an inline Plasma desktop scripting snippet
"\$QDBUS" org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "print(panels().length)"

# Rebuild the desktop entry and service cache (.desktop changes)
kbuildsycoca6

# Restart plasmashell cleanly via systemd user unit
systemctl --user restart plasma-plasmashell.service

# Manage Baloo desktop search indexing
balooctl6 status
balooctl6 disable
balooctl6 purge
```

## Display, Theme, and Module Commands

```bash
# List or change Wayland/X11 outputs and scaling
kscreen-doctor -o

# List or apply Look-and-Feel global themes and color schemes
lookandfeeltool --list
plasma-apply-colorscheme --list-schemes
plasma-apply-wallpaperimage /path/to/wallpaper.png

# Open a specific System Settings module (KCM)
systemsettings kcm_kwinrules
```

## KDE Connect (`kdeconnect-cli`)

`kdeconnect-cli` drives the KDE Connect plugin: device discovery, pairing, file/text sharing, notifications, and remote actions. Most action flags take a target device via `-d <id>` (or `-n <name>`); use `--id-only`/`--name-only` with the list flags to get script-friendly output.

```bash
# Discovery and pairing
kdeconnect-cli --list-devices            # All known (paired) devices
kdeconnect-cli --list-available          # Paired and currently reachable
kdeconnect-cli --refresh                 # Re-scan the network and reconnect
kdeconnect-cli --pair -d <id>            # Request pairing with a device
kdeconnect-cli --unpair -d <id>          # Unpair
kdeconnect-cli --my-id                   # This machine's device id
kdeconnect-cli --ring -d <id>            # Find a device by ringing it
kdeconnect-cli --ping -d <id>            # Ping a device (--ping-msg "text" to show a message)

# Sharing
kdeconnect-cli --share /path/to/file -d <id>     # Send a file or URL
kdeconnect-cli --share-text "text" -d <id>       # Send plain text
kdeconnect-cli --send-clipboard -d <id>          # Push the local clipboard

# Notifications and remote control
kdeconnect-cli --list-notifications -d <id>      # Show notifications on the device
kdeconnect-cli --lock -d <id> / --unlock -d <id> # Lock/unlock a device
kdeconnect-cli --list-commands -d <id>           # Remote commands (e.g. media keys) + ids
kdeconnect-cli --execute-command <id> -d <id>    # Run a remote command by id
kdeconnect-cli -k <key> -d <id>                  # Send a key event

# SMS (needs a paired Android device with SMS plugin)
kdeconnect-cli --send-sms "message" --destination +15551234567 -d <id>
kdeconnect-cli --send-sms "msg" --destination +15551234567 --attachment file:///path/img.png -d <id>

# Backends and filesystem access
kdeconnect-cli --list-backends           # Backend status
kdeconnect-cli --enable-backend <name> / --disable-backend <name>
kdeconnect-cli --mount -d <id>           # Mount the device's filesystem
kdeconnect-cli --get-mount-point -d <id> # Print its mount point
```

## Workflow Rules

1. **Back up before mutating nested groups:** Copy the target file in `~/.config/` (for example, `cp ~/.config/plasma-org.kde.plasma.desktop-appletsrc{,.bak}`) before changing containment or applet sections, because numeric IDs differ per user and machine.
2. **Discover unknown keys via diff:** When a KConfig group or key name is uncertain, snapshot `~/.config/`, ask the user to toggle the option in System Settings, and run `diff -ru` to inspect the exact keys written.
3. **Reload the owning component:** Always trigger the matching reload command (`reconfigure`, `refreshCurrentShell`, `kbuildsycoca6`, or `systemctl --user restart plasma-plasmashell.service`) after writing changes, since running daemons cache config in memory.
4. **Account for `/etc/xdg` shortcut caveats:** Placing global shortcut overrides in `/etc/xdg` does not reliably propagate to newly created user accounts; verify shortcut defaults directly inside `~/.config/kglobalshortcutsrc` when debugging missing bindings.

## Delegating Work

Use the `delegate` tool to keep bulky config exploration out of the main session; a single call accepts an array of tasks that return together. Because children cannot see this conversation, pass every needed path, file name, and command in the task text.

- **Read-only config investigation:** run `delegate` with `read_only: true` to have a child dump and summarize state — e.g. `kreadconfig6` reads across `kwinrc`, `kglobalshortcutsrc`, `kdeglobals`, or grepping `plasma-org.kde.plasma.desktop-appletsrc` — so the bulky output stays in the child and only the findings return.
- **Batched inspection:** pass one array of tasks (one per config file, e.g. `kdeglobals` theme keys, `kwinrulesrc` rules, `powerdevilrc` profiles) to gather all current settings in a single delegate call instead of many main-session commands.
- **Exploring unfamiliar KWin/Plasma config:** delegate `read_only: true` research like listing plasmoids under `~/.config/plasma/plasmoids/` and `/usr/share/plasma/plasmoids/`, or inspecting containment sections, without risking any `kwriteconfig6` writes.
- **Verification after changes:** delegate a `read_only: true` task that re-reads the written keys via `kreadconfig6` and confirms the values took effect (and optionally runs the matching `reconfigure`/`refreshCurrentShell` check) so verification never mutates config.
- **Diff-based key discovery:** for the snapshot-and-toggle diff workflow (Workflow Rule 2), delegate the `diff -ru ~/.config/...` analysis and key-name identification to a child, returning just the discovered KConfig groups/keys.
