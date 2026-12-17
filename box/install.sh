#!/bin/bash
# Installs or updates the bridge on the box and restarts it.
# Run from the Mac: ./install.sh   (BOX=user@host ./install.sh for another ssh target; default "box")
set -euo pipefail
cd "$(dirname "$0")"
BOX="${BOX:-box}"
python3 test_server.py >/dev/null 2>&1 || { python3 test_server.py; exit 1; }
read -r REMOTE_USER REMOTE_HOME < <(ssh "$BOX" 'echo "$(id -un) $HOME"')
UNIT="$(mktemp)"
trap 'rm -f "$UNIT"' EXIT
sed -e "s|__USER__|$REMOTE_USER|g" -e "s|__HOME__|$REMOTE_HOME|g" youtube-tv-bridge.service > "$UNIT"
ssh "$BOX" 'mkdir -p ~/youtube-tv-bridge'
scp -q server.py "$BOX":youtube-tv-bridge/
scp -q "$UNIT" "$BOX":youtube-tv-bridge/youtube-tv-bridge.service
if [ -f bridge.env ]; then scp -q bridge.env "$BOX":youtube-tv-bridge/bridge.env; fi
ssh "$BOX" 'sudo -n install -m 644 ~/youtube-tv-bridge/youtube-tv-bridge.service /etc/systemd/system/youtube-tv-bridge.service \
  && sudo -n systemctl daemon-reload \
  && sudo -n systemctl enable youtube-tv-bridge.service >/dev/null 2>&1 \
  && sudo -n systemctl restart youtube-tv-bridge.service \
  && sleep 1 && systemctl is-active youtube-tv-bridge.service \
  && curl -s --max-time 5 http://127.0.0.1:8016/health; echo'
