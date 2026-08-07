#!/usr/bin/env bash
# VoxKey installer. Idempotent: safe to re-run after a git pull.
#
# Deliberately not silent about the two things that need real consent:
# adding you to the `input` group, and installing a udev rule. Both are
# explained and confirmed before anything happens, because VoxKey's whole
# design rests on exclusive access to your keyboards.
# Usage: ./install.sh [--check]
#   --check   verify prerequisites and exit without changing anything.
#             Useful for a tester reporting back before committing to an
#             install, and for confirming package names on a new distro.
set -euo pipefail

CHECK_ONLY=false
case "${1:-}" in
  --check|-n|--dry-run) CHECK_ONLY=true ;;
  "") ;;
  *) echo "usage: $0 [--check]" >&2; exit 2 ;;
esac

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

# Package names verified against live repositories in August 2026:
# Debian/Ubuntu with dpkg -S on a running system, Fedora / Arch /
# openSUSE by querying each distro's repo in a container. Only the
# pipewire, notify and python rows differ at all. On openSUSE "python3"
# is not a package name but resolves as a capability (-> python313).
if   command -v apt-get >/dev/null; then PM=apt;    INSTALL="sudo apt install"
elif command -v dnf     >/dev/null; then PM=dnf;    INSTALL="sudo dnf install"
elif command -v pacman  >/dev/null; then PM=pacman; INSTALL="sudo pacman -S"
elif command -v zypper  >/dev/null; then PM=zypper; INSTALL="sudo zypper install"
else PM=unknown; INSTALL=""
fi

pkg() {                       # pkg <logical name> -> this distro's package
  case "$1:$PM" in
    ydotool:*)        echo ydotool ;;
    pipewire:apt)     echo pipewire-bin ;;
    pipewire:dnf)     echo pipewire-utils ;;
    pipewire:pacman)  echo pipewire ;;
    pipewire:zypper)  echo pipewire-tools ;;
    clipboard:*)      echo wl-clipboard ;;
    sounds:*)         echo sound-theme-freedesktop ;;
    notify:apt)       echo libnotify-bin ;;
    notify:zypper)    echo libnotify-tools ;;
    notify:*)         echo libnotify ;;
    venv:apt)         echo python3-venv ;;
    venv:pacman)      echo python ;;
    venv:*)           echo python3 ;;
    *)                echo "$1" ;;
  esac
}

missing=()
command -v ydotool   >/dev/null || missing+=("$(pkg ydotool)")
command -v pw-record >/dev/null || missing+=("$(pkg pipewire)")
command -v pw-play   >/dev/null || missing+=("$(pkg pipewire)")
# Test the capability, not the package: Debian splits venv out, Fedora and
# Arch bundle it, and openSUSE renames it per Python release.
python3 -c "import venv, ensurepip" 2>/dev/null || missing+=("$(pkg venv)")

# Optional. Each is guarded by shutil.which() at runtime, so a missing one
# costs a feature, never a crash.
command -v wl-copy >/dev/null \
  || warn "optional 'wl-copy' missing -> no clipboard copy ($(pkg clipboard))"
command -v notify-send >/dev/null \
  || warn "optional 'notify-send' missing -> no notifications ($(pkg notify))"
[[ -d /usr/share/sounds/freedesktop/stereo ]] \
  || warn "optional sound theme missing -> no audio cues ($(pkg sounds))"

if ((${#missing[@]})); then
  # shellcheck disable=SC2207
  uniq=($(printf '%s\n' "${missing[@]}" | sort -u))
  if [[ $PM == unknown ]]; then
    die "Unrecognised package manager. VoxKey needs these commands on PATH:
    ydotool ydotoold pw-record pw-play      and Python 3.9+ with venv
  Optional: wl-copy, notify-send, the freedesktop sound theme."
  fi
  die "Missing required packages. Run:
    $INSTALL ${uniq[*]}"
fi
echo "    required tools present (package manager: $PM)"

if $CHECK_ONLY; then
  say "Check only - nothing was changed"
  { . /etc/os-release 2>/dev/null || true
    echo "    distro:  ${PRETTY_NAME:-unknown}"
    echo "    desktop: ${XDG_CURRENT_DESKTOP:-none}"
    echo "    session: ${XDG_SESSION_TYPE:-unknown}"
    echo "    manager: $PM"
    echo "    input:   $(id -nG | tr ' ' '\n' | grep -qx input \
                        && echo "in group" || echo "NOT in group - install.sh will offer to add you")"
    echo "    udev:    $([[ -f "$UDEV" ]] && echo present || echo "missing - install.sh will offer to add it")"
    echo "    uinput:  $(stat -c '%A %U:%G' /dev/uinput 2>&1)"
  }
  echo
  echo "    Prerequisites satisfied. Run without --check to install."
  exit 0
fi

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
  $need_group && echo "    TODO: add $(id -un) to group 'input'"
  $need_udev  && echo "    TODO: install $UDEV"
  read -rp "    Proceed with sudo for the above? [y/N] " ans
  [[ "${ans,,}" == y* ]] || die "Declined. Nothing has been changed."
  $need_group && sudo usermod -aG input "$(id -un)"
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
install -m 644 "$SRC/voxkey.service" "$UNITS/voxkey.service"

# Some distros ship their own unit that runs ydotoold, and they do not agree
# on the name: Debian/Ubuntu call it ydotool.service, others ydotoold.service.
# Only the exact name ydotoold.service used to be checked here, so on Ubuntu
# ours was installed alongside the distro's. Both then raced for
# /run/user/$UID/.ydotool_socket, and the loser exited 2 and restarted every
# RestartSec forever. Check every known name before installing ours.
provider=""
for unit in ydotool.service ydotoold.service; do
  # A copy we installed on an earlier run is not the distro's.
  [[ -f "$UNITS/$unit" ]] && continue
  if systemctl --user cat "$unit" >/dev/null 2>&1; then
    provider="$unit"
    break
  fi
done

if [[ -n "$provider" ]]; then
  echo "    ydotoold already provided by $provider; keeping it"
  # An older VoxKey may have left the duplicate that crash-loops.
  if [[ -f "$UNITS/ydotoold.service" ]]; then
    systemctl --user disable --now ydotoold.service >/dev/null 2>&1 || true
    rm -f "$UNITS/ydotoold.service"
    echo "    removed our duplicate ydotoold.service"
  fi
elif ! command -v ydotoold >/dev/null; then
  # Ubuntu 24.04's ydotool is 0.1.8, which ships NO ydotoold at all (verified:
  # dpkg -L ydotool lists only /usr/bin/ydotool) and drives /dev/uinput
  # directly. Installing our unit there enables a service whose ExecStart does
  # not exist, so it sits permanently failed for no reason.
  echo "    no ydotoold on this system; ydotool types directly, no daemon needed"
  provider=""
else
  install -m 644 "$SRC/ydotoold.service" "$UNITS/ydotoold.service"
  provider="ydotoold.service"
fi

systemctl --user daemon-reload
if [[ -n "$provider" ]]; then
  systemctl --user enable --now "$provider" \
    || warn "could not enable $provider as a user unit; if your distro runs it
    system-wide that is fine - check: systemctl status ydotoold"
fi
systemctl --user enable --now voxkey.service
echo "    enabled: ${provider:+$provider, }voxkey"

# --------------------------------------------------------------- extension
if [[ "${XDG_CURRENT_DESKTOP:-}" == *GNOME* ]]; then
  say "GNOME top-bar indicator"

  # VoxKey was called voice-type before the rename, and that extension watched
  # $XDG_RUNTIME_DIR/voice-type.state. The daemon now writes voxkey.state, so
  # leaving the old one enabled is worse than useless: it stays enabled and
  # invisible, waiting on a file nothing writes, while ours sits switched off.
  legacy="$HOME/.local/share/gnome-shell/extensions/voice-type@local"
  if [[ -d "$legacy" ]]; then
    command -v gnome-extensions >/dev/null \
      && gnome-extensions disable voice-type@local >/dev/null 2>&1 || true
    rm -rf "$legacy"
    echo "    removed the old voice-type@local indicator"
  fi

  mkdir -p "$EXT"
  install -m 644 "$SRC/gnome-extension/"* "$EXT/"
  if command -v gnome-extensions >/dev/null; then
    # A just-copied extension is unknown to the shell until it rescans, so a
    # first enable can fail on a directory that is in fact perfectly good.
    if ! gnome-extensions enable voxkey@local 2>/dev/null; then
      warn "GNOME has not picked the extension up yet. Once you log back in:"
      warn "    gnome-extensions enable voxkey@local"
    fi
  fi
  warn "On Wayland the indicator appears only after you log out and back in.
    Until then, voxkey also can't confirm which window is focused, so it
    will transcribe and copy to the clipboard instead of typing directly."
else
  warn "Not a GNOME session: voxkey has no way to confirm which window is
    focused when it types, so as a safety measure it will transcribe and
    copy every dictation to the clipboard instead of typing it directly."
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
