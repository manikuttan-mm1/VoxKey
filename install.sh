#!/usr/bin/env bash
# VoxKey installer. Idempotent: safe to re-run after a git pull.
#
# Deliberately not silent about the two things that need real consent:
# adding you to the `input` group, and installing a udev rule. Both are
# explained and confirmed before anything happens, because VoxKey's whole
# design rests on exclusive access to your keyboards.
set -euo pipefail

DEST="$HOME/.local/share/voxkey"
BIN="$HOME/.local/bin"
UNITS="$HOME/.config/systemd/user"
EXT="$HOME/.local/share/gnome-shell/extensions/voxkey@local"
UDEV="/etc/udev/rules.d/60-uinput.rules"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say()  { printf '\n\033[1m==> %s\033[0m\n' "$1"; }
warn() { printf '\033[33m    %s\033[0m\n' "$1"; }
die()  { printf '\033[31mERROR: %s\033[0m\n' "$1" >&2; exit 1; }

# ---------------------------------------------------------------- preflight
say "Checking this machine can run VoxKey"

[[ "$(uname -s)" == Linux ]] || die "VoxKey is Linux-only (needs uinput/evdev)."
command -v systemctl >/dev/null || die "systemd user units are required."
[[ -e /dev/uinput ]] || die "/dev/uinput missing. Try: sudo modprobe uinput"

if [[ "${XDG_SESSION_TYPE:-}" != "wayland" ]]; then
  warn "Session is '${XDG_SESSION_TYPE:-unknown}', not wayland."
  warn "Typing via ydotool should still work; clipboard copy (wl-copy) will not."
fi

missing=()
for pair in "ydotool:ydotool" "pw-record:pipewire-bin" "pw-play:pipewire-bin"; do
  cmd=${pair%%:*}; pkg=${pair##*:}
  command -v "$cmd" >/dev/null || missing+=("$pkg")
done
# Optional; each is guarded by shutil.which() at runtime.
for pair in "wl-copy:wl-clipboard" "notify-send:libnotify-bin"; do
  cmd=${pair%%:*}; pkg=${pair##*:}
  command -v "$cmd" >/dev/null || warn "optional '$cmd' missing (apt install $pkg)"
done
[[ -d /usr/share/sounds/freedesktop/stereo ]] \
  || warn "optional sound theme missing (apt install sound-theme-freedesktop)"

if ((${#missing[@]})); then
  # shellcheck disable=SC2207
  uniq=($(printf '%s\n' "${missing[@]}" | sort -u))
  die "Missing required packages. Run:
    sudo apt install ${uniq[*]}
  (Fedora: ydotool pipewire-utils | Arch: ydotool pipewire)"
fi
echo "    required tools present"

# ------------------------------------------------------------- permissions
say "Keyboard access"
cat <<'EOF'
    VoxKey works by taking EXCLUSIVE control of every keyboard on this
    machine (EVIOCGRAB) and re-emitting each keystroke through a virtual
    device. That is how a hold-to-talk key can be swallowed cleanly on
    GNOME Wayland. Consequences you should accept knowingly:

      * The daemon sees every key you press, including passwords. It does
        not log them; `log.transcripts` is false by default and covers
        dictation only. Read _handle() in ptt_server.py and verify.
      * It needs your user in the `input` group, which grants read access
        to all input devices for ANY program you run - not just VoxKey.
      * If the process dies the kernel drops the grabs instantly, so a
        crash cannot leave you without a keyboard.
EOF

need_group=false; need_udev=false
id -nG | tr ' ' '\n' | grep -qx input || need_group=true
[[ -f "$UDEV" ]] || need_udev=true

if $need_group || $need_udev; then
  $need_group && echo "    TODO: add $USER to group 'input'"
  $need_udev  && echo "    TODO: install $UDEV"
  read -rp "    Proceed with sudo for the above? [y/N] " ans
  [[ "${ans,,}" == y* ]] || die "Declined. Nothing has been changed."
  $need_group && sudo usermod -aG input "$USER"
  if $need_udev; then
    echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
      | sudo tee "$UDEV" >/dev/null
    sudo udevadm control --reload && sudo udevadm trigger
  fi
  $need_group && warn "LOG OUT AND BACK IN before VoxKey can grab keyboards."
else
  echo "    already in 'input' group and udev rule present"
fi

# ------------------------------------------------------------------- files
say "Installing to $DEST"
mkdir -p "$DEST" "$BIN" "$UNITS" "$HOME/.config/voxkey"
for f in ptt_server.py config.py commands.py streaming.py; do
  install -m 644 "$SRC/$f" "$DEST/$f"
done
install -m 755 "$SRC/voxkey-cli.py"   "$DEST/voxkey-cli.py"
install -m 755 "$SRC/voxkey-model.sh" "$DEST/voxkey-model.sh"
ln -sf "$DEST/voxkey-cli.py"   "$BIN/voxkey"
ln -sf "$DEST/voxkey-model.sh" "$BIN/voxkey-model"

case ":$PATH:" in
  *":$BIN:"*) ;;
  *) warn "$BIN is not on your PATH; the 'voxkey' command will not resolve." ;;
esac

# Migrate config from the pre-rename layout, if any.
if [[ -d "$HOME/.config/voice-type" && ! -e "$HOME/.config/voxkey/config.yaml" ]]; then
  cp -n "$HOME/.config/voice-type/"* "$HOME/.config/voxkey/" 2>/dev/null || true
  warn "copied old ~/.config/voice-type settings into ~/.config/voxkey"
fi

say "Python environment"
if [[ ! -x "$DEST/venv/bin/python" ]]; then
  python3 -m venv "$DEST/venv"
fi
"$DEST/venv/bin/pip" -q install --upgrade pip
"$DEST/venv/bin/pip" -q install -r "$SRC/requirements.txt"
echo "    venv ready: $("$DEST/venv/bin/python" --version)"

# ---------------------------------------------------------------- services
say "systemd user services"
install -m 644 "$SRC/voxkey.service"   "$UNITS/voxkey.service"
install -m 644 "$SRC/ydotoold.service" "$UNITS/ydotoold.service"
systemctl --user daemon-reload
systemctl --user enable --now ydotoold.service
systemctl --user enable --now voxkey.service
echo "    enabled: ydotoold, voxkey"

# --------------------------------------------------------------- extension
if [[ "${XDG_CURRENT_DESKTOP:-}" == *GNOME* ]]; then
  say "GNOME top-bar indicator"
  mkdir -p "$EXT"
  install -m 644 "$SRC/gnome-extension/"* "$EXT/"
  if command -v gnome-extensions >/dev/null; then
    gnome-extensions enable voxkey@local 2>/dev/null \
      || warn "enable it manually: gnome-extensions enable voxkey@local"
  fi
  warn "On Wayland the indicator appears only after you log out and back in."
fi

# ------------------------------------------------------------------- done
say "Installed"
cat <<EOF
    First start downloads the Whisper model (small.en, ~460 MB). Until that
    finishes nothing will be transcribed. Watch it:

      journalctl --user -u voxkey -f

    Then hold Right Ctrl and speak. Other keys:
      Right Ctrl + Shift   also copy the transcript to the clipboard
      Right Alt            polish via cleanup.command (optional, needs a CLI)

      voxkey --commands    list spoken commands
      voxkey --status      health check
EOF
$need_group && warn "Reminder: log out and back in for group 'input' to apply."
exit 0
