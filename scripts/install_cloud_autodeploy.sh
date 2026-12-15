#!/usr/bin/env bash
# Install systemd oneshot + 2-minute timer for scripts/cloud_update.sh on Oracle Cloud.
set -euo pipefail

ROOT="/home/opc/ai-stock"
UPDATE_SCRIPT="${ROOT}/scripts/cloud_update.sh"
SERVICE_PATH="/etc/systemd/system/ai-stock-autodeploy.service"
TIMER_PATH="/etc/systemd/system/ai-stock-autodeploy.timer"

if [[ ! -f "$UPDATE_SCRIPT" ]]; then
  echo "[FAIL] missing ${UPDATE_SCRIPT}" >&2
  exit 1
fi

chmod +x "$UPDATE_SCRIPT" "${ROOT}/scripts/install_cloud_autodeploy.sh" 2>/dev/null || true
# SELinux: allow executing scripts under home
if command -v chcon >/dev/null 2>&1; then
  sudo chcon -R -t bin_t "${ROOT}/scripts/" 2>/dev/null || true
fi

sudo tee "$SERVICE_PATH" >/dev/null <<'EOF'
[Unit]
Description=ai-stock safe auto-deploy from GitHub main
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=opc
WorkingDirectory=/home/opc/ai-stock
Environment=TZ=Asia/Seoul
Environment=PYTHONUNBUFFERED=1
# bash wrapper: systemd 203/EXEC 방지 (+x 유실·home SELinux에서도 기동)
ExecStart=/bin/bash /home/opc/ai-stock/scripts/cloud_update.sh
Nice=10

[Install]
WantedBy=multi-user.target
EOF

sudo tee "$TIMER_PATH" >/dev/null <<'EOF'
[Unit]
Description=Run ai-stock auto-deploy every 2 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=2min
AccuracySec=30s
Unit=ai-stock-autodeploy.service

[Install]
WantedBy=timers.target
EOF

# Fix SELinux labels for unit files written via tee from home context
if command -v restorecon >/dev/null 2>&1; then
  sudo restorecon -v "$SERVICE_PATH" "$TIMER_PATH" 2>/dev/null || true
fi

sudo systemctl daemon-reload
sudo systemctl enable --now ai-stock-autodeploy.timer
echo "==== timers ===="
sudo systemctl list-timers ai-stock-autodeploy.timer --no-pager || true
echo "==== manual oneshot ===="
sudo systemctl start ai-stock-autodeploy.service
sleep 2
systemctl is-active ai-stock.service || true
journalctl -u ai-stock-autodeploy.service -n 30 --no-pager || true
echo "[OK] ai-stock-autodeploy.timer enabled"
