#!/usr/bin/env bash
# Switch the dictation model and restart the daemon.
#
#   voxkey-model                 show the current model
#   voxkey-model distil-medium.en   more accurate, ~1.7x slower
#   voxkey-model small.en           the default: fastest usable
#
# The first run of a new model downloads it (small.en 460MB, distil-medium.en
# ~1.5GB) and the daemon is unusable until that finishes; watch it with
#   journalctl --user -u voxkey -f
set -euo pipefail

DIR="$HOME/.config/systemd/user/voxkey.service.d"
CONF="$DIR/model.conf"

if [[ $# -eq 0 ]]; then
  if [[ -f "$CONF" ]]; then
    echo "model: $(sed -n 's/^Environment=VOXKEY_MODEL=//p' "$CONF")"
  else
    echo "model: small.en (default)"
  fi
  echo "available: small.en  distil-small.en  distil-medium.en  medium.en"
  exit 0
fi

mkdir -p "$DIR"
printf '[Service]\nEnvironment=VOXKEY_MODEL=%s\n' "$1" > "$CONF"
systemctl --user daemon-reload
systemctl --user restart voxkey.service
echo "switched to $1; loading (first use of a new model downloads it)"
