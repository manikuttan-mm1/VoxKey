#!/usr/bin/env bash
# Removes VoxKey. Anything that grabs your keyboard owes you a clean exit.
#
# Leaves alone, on purpose:
#   ~/.config/voxkey/      your settings and vocabulary
#   ~/.cache/huggingface/  the Whisper models (large; shared with other tools)
#   the `input` group and the udev rule (other software may rely on them)
# Each is printed at the end so you can remove it yourself if you want.
set -euo pipefail

DEST="$HOME/.local/share/voxkey"
BIN="$HOME/.local/bin"
UNITS="$HOME/.config/systemd/user"
EXT="$HOME/.local/share/gnome-shell/extensions/voxkey@local"

say() { printf '\n\033[1m==> %s\033[0m\n' "$1"; }

say "Stopping services"
# ydotoold is left running: other tools may use it, and stopping it is not
# required to remove VoxKey.
systemctl --user disable --now voxkey.service 2>/dev/null || true
rm -f "$UNITS/voxkey.service"
systemctl --user daemon-reload
echo "    voxkey.service stopped and removed"
echo "    ydotoold.service left in place (shared; remove manually if unused)"

say "Removing files"
if command -v gnome-extensions >/dev/null; then
  gnome-extensions disable voxkey@local 2>/dev/null || true
fi
rm -rf "$EXT" "$DEST"
rm -f "$BIN/voxkey" "$BIN/voxkey-model"
rm -f "${XDG_RUNTIME_DIR:-/tmp}/voxkey.sock" "${XDG_RUNTIME_DIR:-/tmp}/voxkey.state"
echo "    removed $DEST, $EXT, and the CLI symlinks"

say "Uninstalled. Your keyboards are no longer grabbed."
cat <<EOF
    Kept, in case you reinstall - delete by hand if you want them gone:

      rm -rf ~/.config/voxkey          # settings and vocabulary
      rm -rf ~/.cache/huggingface      # Whisper models (may be shared!)
      sudo gpasswd -d $USER input      # revoke input-device access
      sudo rm /etc/udev/rules.d/60-uinput.rules
EOF
