#!/bin/sh
# Deploy to a Proxmox host from Git Bash or Linux:
#   PVE_HOST=root@<host> [PVE_KEY=~/.ssh/key] sh deploy.sh
# Needs dashboard/config.json (copy config.example.json). First run also installs
# cage + chromium and a kiosk user on the host.
set -e
cd "$(dirname "$0")"
H="${PVE_HOST:?set PVE_HOST, e.g. PVE_HOST=root@10.0.10.25}"
K="${PVE_KEY:-$HOME/.ssh/id_ed25519}"
[ -f config.json ] || { echo "config.json missing: cp config.example.json config.json and edit it"; exit 1; }
ssh -i "$K" "$H" 'mkdir -p /opt/pve-dashboard'
scp -i "$K" server.py index.html "$H:/opt/pve-dashboard/"
scp -i "$K" config.json "$H:/opt/pve-dashboard/config.json"
ssh -i "$K" "$H" 'chmod 600 /opt/pve-dashboard/config.json'
scp -i "$K" systemd/pve-dashboard.service systemd/pve-kiosk.service "$H:/etc/systemd/system/"
scp -i "$K" pve-screen "$H:/usr/local/bin/"
ssh -i "$K" "$H" '
  set -e
  chmod +x /usr/local/bin/pve-screen
  command -v cage >/dev/null && command -v chromium >/dev/null || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends cage chromium fonts-dejavu-core; }
  id kiosk >/dev/null 2>&1 || useradd -m -s /usr/sbin/nologin -G video,render,input kiosk
  systemctl daemon-reload
  systemctl enable --now pve-dashboard
  systemctl restart pve-dashboard
  systemctl disable --now getty@tty1 2>/dev/null || true
  systemctl enable pve-kiosk
  systemctl restart pve-kiosk
'
echo "Dashboard: http://${H#*@}:$(python3 -c 'import json;print(json.load(open("config.json")).get("port",8099))' 2>/dev/null || echo 8099)"
