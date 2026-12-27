#!/usr/bin/env bash
# Install ai-stock-dashboard.service + Nginx reverse proxy on Oracle Linux.
set -euo pipefail

ROOT="/home/opc/ai-stock"
PYTHON="${ROOT}/.venv-py311/bin/python"
UVICORN="${ROOT}/.venv-py311/bin/uvicorn"
SERVICE_PATH="/etc/systemd/system/ai-stock-dashboard.service"
ENV_FILE="/etc/ai-stock-dashboard.env"
NGINX_CONF="/etc/nginx/conf.d/ai-stock-dashboard.conf"

if [[ ! -x "$UVICORN" ]]; then
  echo "[FAIL] missing uvicorn at ${UVICORN} — run: ${ROOT}/.venv-py311/bin/pip install -r ${ROOT}/requirements.txt" >&2
  exit 1
fi

chmod +x "${ROOT}/scripts/install_dashboard_service.sh" 2>/dev/null || true
if command -v chcon >/dev/null 2>&1; then
  sudo chcon -R -t bin_t "${ROOT}/scripts/" 2>/dev/null || true
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "[INFO] creating ${ENV_FILE} (fill DASHBOARD_* values)"
  sudo tee "$ENV_FILE" >/dev/null <<'EOF'
# Dashboard auth — never commit this file
DASHBOARD_USERNAME=admin
# Generate hash:
#   /home/opc/ai-stock/.venv-py311/bin/python -c "from dashboard.auth import hash_password; print(hash_password('YOUR_PASSWORD'))"
DASHBOARD_PASSWORD_HASH=
DASHBOARD_SECRET_KEY=
EOF
  sudo chmod 600 "$ENV_FILE"
  sudo chown root:root "$ENV_FILE"
fi

sudo tee "$SERVICE_PATH" >/dev/null <<EOF
[Unit]
Description=ai-stock public read-only web dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=opc
WorkingDirectory=${ROOT}
Environment=TZ=Asia/Seoul
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-${ENV_FILE}
# python -m uvicorn via bash: avoids systemd 203/EXEC on venv binaries under home (SELinux)
ExecStart=/bin/bash -c 'exec ${PYTHON} -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000 --workers 1'
Restart=on-failure
RestartSec=3
Nice=5
MemoryMax=80M

[Install]
WantedBy=multi-user.target
EOF

if command -v restorecon >/dev/null 2>&1; then
  sudo restorecon -v "$SERVICE_PATH" 2>/dev/null || true
fi

# Nginx
if ! command -v nginx >/dev/null 2>&1; then
  echo "[INFO] installing nginx"
  sudo dnf install -y nginx || sudo yum install -y nginx
fi

sudo mkdir -p /usr/share/nginx/html
sudo tee /usr/share/nginx/html/dashboard-restart.html >/dev/null <<'HTML'
<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>대시보드 재시작 중</title>
</head>
<body>
  <p>대시보드를 다시 시작하는 중입니다. 잠시 후 다시 시도해 주세요.</p>
</body>
</html>
HTML

sudo tee "$NGINX_CONF" >/dev/null <<'EOF'
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;

    client_max_body_size 1m;

    error_page 502 503 504 /dashboard-restart.html;
    location = /dashboard-restart.html {
        root /usr/share/nginx/html;
        internal;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 3600s;
    }

    location /api/events/stream {
        proxy_pass http://127.0.0.1:8000/api/events/stream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding off;
        proxy_read_timeout 3600s;
    }
}
EOF

# SELinux: allow nginx → 127.0.0.1:8000 proxy
if command -v setsebool >/dev/null 2>&1; then
  sudo setsebool -P httpd_can_network_connect 1 || true
fi

sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx || sudo systemctl restart nginx

# Firewalld (OS level). Oracle Cloud VCN Security List must ALSO allow TCP 80/443.
if command -v firewall-cmd >/dev/null 2>&1; then
  sudo firewall-cmd --permanent --add-service=http || true
  sudo firewall-cmd --permanent --add-service=https || true
  sudo firewall-cmd --reload || true
fi

sudo systemctl daemon-reload
sudo systemctl enable --now ai-stock-dashboard.service
sleep 2
systemctl is-active ai-stock-dashboard.service || true
curl -sS http://127.0.0.1:8000/health || true
echo
echo "==== NEXT STEPS ===="
echo "1) Set password hash (do not put plaintext password in Git):"
echo "   ${PYTHON} -c \"from dashboard.auth import hash_password; print(hash_password('YOUR_PASSWORD'))\""
echo "   sudoedit ${ENV_FILE}   # set DASHBOARD_USERNAME / DASHBOARD_PASSWORD_HASH / DASHBOARD_SECRET_KEY"
echo "   openssl rand -hex 32   # for DASHBOARD_SECRET_KEY"
echo "   sudo systemctl restart ai-stock-dashboard.service"
echo "2) Oracle Cloud Console → VCN → Security List (ingress) → Allow TCP port 80 (and 443 if HTTPS)"
echo "   Source: your IP / 0.0.0.0/0 (prefer lock to your IP)"
echo "3) Open: http://129.203.199.180/login"
echo "[OK] ai-stock-dashboard.service + nginx installed"
