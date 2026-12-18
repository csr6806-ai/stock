#!/usr/bin/env bash
# Oracle Cloud safe update: fetch/pull main → validate → restart ai-stock (rollback on failure).
# Protected runtime files are gitignored and must never be deleted/overwritten by this script:
#   config/config.py, config/data/settings.json, auto_stops/deferred_sells/external_accounts, logs/
set -euo pipefail

ROOT="/home/opc/ai-stock"
LOCK="/tmp/ai-stock-deploy.lock"
PYTHON="${ROOT}/.venv-py311/bin/python"
PIP="${ROOT}/.venv-py311/bin/pip"
SERVICE="ai-stock"
BRANCH="main"
FORCE=0
NOTIFY_LOG="${ROOT}/logs/deploy_notify.log"
HALT_FLAG="${ROOT}/config/data/server_halt.flag"

for arg in "$@"; do
  case "$arg" in
    --force|-f) FORCE=1 ;;
  esac
done

log() { echo "[cloud_update] $*"; }

log_notify() {
  # Always visible in journalctl; also append file when possible
  local msg="$1"
  log "notify: ${msg}"
  mkdir -p "$(dirname "$NOTIFY_LOG")" 2>/dev/null || true
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$msg" >>"$NOTIFY_LOG" 2>/dev/null || true
}

service_active() {
  sudo systemctl is-active --quiet "$SERVICE"
}

service_status_detail() {
  # e.g. active / inactive / failed
  sudo systemctl is-active "$SERVICE" 2>/dev/null || echo "unknown"
}

ensure_autodeploy_timer() {
  # 머지 후 적용·재기동 폴링: 30초 (구버전 2분 → 승격)
  local timer_path="/etc/systemd/system/ai-stock-autodeploy.timer"
  local want_interval="OnUnitActiveSec=30s"
  if [[ ! -f "$timer_path" ]]; then
    log "autodeploy timer not installed — skip interval sync"
    return 0
  fi
  if grep -q "^${want_interval}$" "$timer_path" 2>/dev/null; then
    return 0
  fi
  log "updating ai-stock-autodeploy.timer → 30s"
  sudo tee "$timer_path" >/dev/null <<'EOF'
[Unit]
Description=Run ai-stock auto-deploy every 30 seconds

[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=5s
Unit=ai-stock-autodeploy.service

[Install]
WantedBy=timers.target
EOF
  if command -v restorecon >/dev/null 2>&1; then
    sudo restorecon -v "$timer_path" 2>/dev/null || true
  fi
  sudo systemctl daemon-reload
  sudo systemctl restart ai-stock-autodeploy.timer || sudo systemctl enable --now ai-stock-autodeploy.timer || true
  log "autodeploy timer interval synced to 30s"
}

# Telegram via utils.cloud_deploy_notify — never fail the deploy on notify errors.
# stderr is kept so journalctl shows import/send failures.
notify_py() {
  local kind="$1"
  shift || true
  if [[ ! -x "$PYTHON" ]]; then
    log_notify "FAIL python missing (${PYTHON}) — telegram skipped kind=${kind}"
    return 0
  fi
  (
    cd "$ROOT" || exit 0
    export DEPLOY_NOTIFY_KIND="$kind"
    export DEPLOY_NOTIFY_SHORT="${DEPLOY_NOTIFY_SHORT:-}"
    export DEPLOY_NOTIFY_PREV="${DEPLOY_NOTIFY_PREV:-}"
    export DEPLOY_NOTIFY_REASON="${DEPLOY_NOTIFY_REASON:-}"
    export DEPLOY_NOTIFY_ATTEMPTED="${DEPLOY_NOTIFY_ATTEMPTED:-}"
    export DEPLOY_NOTIFY_SUBJECTS="${DEPLOY_NOTIFY_SUBJECTS:-}"
    export DEPLOY_NOTIFY_PATHS="${DEPLOY_NOTIFY_PATHS:-}"
    export DEPLOY_NOTIFY_PIP="${DEPLOY_NOTIFY_PIP:-0}"
    export DEPLOY_NOTIFY_PYTEST="${DEPLOY_NOTIFY_PYTEST:-0}"
    export DEPLOY_NOTIFY_SERVICE="$SERVICE"
    export DEPLOY_NOTIFY_RESTART_OK="${DEPLOY_NOTIFY_RESTART_OK:-1}"
    export DEPLOY_NOTIFY_RESTART_DETAIL="${DEPLOY_NOTIFY_RESTART_DETAIL:-}"
    if "$PYTHON" - <<'PY'
import os
import sys
from utils.cloud_deploy_notify import (
    append_notify_log,
    format_deploy_rollback,
    format_deploy_success,
    send_deploy_message,
)

kind = os.environ.get("DEPLOY_NOTIFY_KIND", "")
subjects = [s for s in os.environ.get("DEPLOY_NOTIFY_SUBJECTS", "").split("\n") if s.strip()]
paths = [p for p in os.environ.get("DEPLOY_NOTIFY_PATHS", "").split("\n") if p.strip()]
restart_ok = os.environ.get("DEPLOY_NOTIFY_RESTART_OK", "1") == "1"
restart_detail = os.environ.get("DEPLOY_NOTIFY_RESTART_DETAIL", "")
service = os.environ.get("DEPLOY_NOTIFY_SERVICE", "ai-stock")
try:
    if kind == "success":
        text = format_deploy_success(
            short=os.environ.get("DEPLOY_NOTIFY_SHORT", ""),
            prev_short=os.environ.get("DEPLOY_NOTIFY_PREV", ""),
            subjects=subjects,
            paths=paths,
            service=service,
            pip_ran=os.environ.get("DEPLOY_NOTIFY_PIP", "0") == "1",
            tests_ran=os.environ.get("DEPLOY_NOTIFY_PYTEST", "0") == "1",
            restart_ok=restart_ok,
            restart_detail=restart_detail,
        )
    elif kind == "rollback":
        text = format_deploy_rollback(
            reason=os.environ.get("DEPLOY_NOTIFY_REASON", "unknown"),
            restored=os.environ.get("DEPLOY_NOTIFY_PREV", ""),
            attempted_short=os.environ.get("DEPLOY_NOTIFY_ATTEMPTED", ""),
            subjects=subjects,
            service=service,
            restart_ok=restart_ok,
            restart_detail=restart_detail,
        )
    else:
        append_notify_log(f"FAIL unknown kind={kind!r}")
        raise SystemExit(0)
    ok = send_deploy_message(text)
    raise SystemExit(0 if ok else 1)
except Exception as exc:
    append_notify_log(f"FAIL notify_py exception: {exc}")
    raise SystemExit(1)
PY
    then
      log_notify "OK telegram kind=${kind}"
    else
      log_notify "FAIL telegram kind=${kind} (see logs/deploy_notify.log)"
    fi
  )
}

rollback() {
  local prev="$1"
  local reason="$2"
  local attempted restart_detail restart_ok
  attempted="$(git rev-parse --short HEAD 2>/dev/null || echo "")"
  log "[FAIL] ${reason} — rolling back to ${prev}"
  cd "$ROOT"
  git reset --hard "$prev" || true
  sudo systemctl restart "$SERVICE" || true
  sleep 3
  restart_detail="$(service_status_detail)"
  if service_active; then
    restart_ok=1
  else
    restart_ok=0
  fi
  DEPLOY_NOTIFY_PREV="$prev"
  DEPLOY_NOTIFY_REASON="$reason"
  DEPLOY_NOTIFY_ATTEMPTED="$attempted"
  DEPLOY_NOTIFY_SUBJECTS="${DEPLOY_NOTIFY_SUBJECTS:-}"
  DEPLOY_NOTIFY_RESTART_OK="$restart_ok"
  DEPLOY_NOTIFY_RESTART_DETAIL="롤백 후 ${restart_detail}"
  notify_py rollback
  log "[FAIL] Rolled back to ${prev} (restart=${restart_detail})"
  exit 1
}

# Exclusive lock — overlapping runs exit cleanly
exec 9>"$LOCK"
if ! flock -n 9; then
  log "another deploy is running — exit"
  exit 0
fi

cd "$ROOT"
PREV_COMMIT="$(git rev-parse HEAD)"
log "PREV_COMMIT=${PREV_COMMIT}"

# telegram `halt` — 로컬 PC 전환 등으로 완전 정지. 플래그가 있으면 서비스 재기동 금지.
server_halted() { [[ -f "$HALT_FLAG" ]]; }

git fetch origin "$BRANCH"

LOCAL="$(git rev-parse HEAD)"
REMOTE="$(git rev-parse "origin/${BRANCH}")"
if [[ "$LOCAL" == "$REMOTE" && "$FORCE" -eq 0 ]]; then
  if server_halted; then
    log "already up-to-date (${LOCAL}) — server halt active, skip restart"
  else
    log "already up-to-date (${LOCAL}) — no Telegram (skip spam)"
  fi
  exit 0
fi

log "pulling origin/${BRANCH} (${LOCAL} -> ${REMOTE})"
# scripts/ 로컬 dirt(특히 chmod +x 모드만 변경)가 ff-only pull 을 막지 않게 폐기
git checkout -- scripts/ 2>/dev/null || true
git pull --ff-only origin "$BRANCH"
# systemd direct-exec 및 수동 실행을 위해 스크립트 실행 비트 복구
chmod +x "${ROOT}/scripts/"*.sh 2>/dev/null || true
if command -v chcon >/dev/null 2>&1; then
  chcon -R -t bin_t "${ROOT}/scripts/" 2>/dev/null || true
fi
if server_halted; then
  log "server_halt.flag present — code pulled, skipping ensure_autodeploy_timer / service restart"
  SHORT="$(git rev-parse --short HEAD)"
  log "[OK] halt: updated to ${SHORT} without restart (was ${PREV_COMMIT:0:7})"
  exit 0
fi
ensure_autodeploy_timer
NEW_COMMIT="$(git rev-parse HEAD)"

CHANGED="$(git diff --name-only "$PREV_COMMIT" HEAD || true)"
SUBJECTS="$(git log --format='%s' "${PREV_COMMIT}..HEAD" || true)"
log "changed files:"$'\n'"${CHANGED}"

DEPLOY_NOTIFY_SUBJECTS="$SUBJECTS"
DEPLOY_NOTIFY_PATHS="$CHANGED"
DEPLOY_NOTIFY_PIP=0
DEPLOY_NOTIFY_PYTEST=0

# Never touch protected runtime paths explicitly
while IFS= read -r f; do
  [[ -z "$f" ]] && continue
  case "$f" in
    config/config.py|config/data/settings.json|config/data/auto_stops.json|config/data/deferred_sells.json|config/data/external_accounts.json|logs/*)
      log "[WARN] protected path listed in diff (should be gitignored): $f"
      ;;
  esac
done <<< "$CHANGED"

if echo "$CHANGED" | grep -qx 'requirements.txt'; then
  log "requirements.txt changed — pip install"
  if ! "$PIP" install -r requirements.txt; then
    rollback "$PREV_COMMIT" "pip install failed"
  fi
  DEPLOY_NOTIFY_PIP=1
fi

# Pre-restart validation: py_compile changed .py files
mapfile -t PY_FILES < <(echo "$CHANGED" | grep -E '\.py$' || true)
if [[ ${#PY_FILES[@]} -gt 0 ]]; then
  log "py_compile ${#PY_FILES[@]} file(s)"
  if ! "$PYTHON" -m py_compile "${PY_FILES[@]}"; then
    rollback "$PREV_COMMIT" "py_compile failed"
  fi
fi

# pytest if available
if "$PYTHON" -c 'import pytest' 2>/dev/null; then
  log "running pytest"
  if ! "$PYTHON" -m pytest -q; then
    rollback "$PREV_COMMIT" "pytest failed"
  fi
  DEPLOY_NOTIFY_PYTEST=1
else
  log "pytest not installed — skip"
fi

log "restart ${SERVICE}"
if ! sudo systemctl restart "$SERVICE"; then
  rollback "$PREV_COMMIT" "systemctl restart failed"
fi
sleep 5
RESTART_DETAIL="$(service_status_detail)"
if ! service_active; then
  DEPLOY_NOTIFY_RESTART_OK=0
  DEPLOY_NOTIFY_RESTART_DETAIL="$RESTART_DETAIL"
  rollback "$PREV_COMMIT" "service not active after restart"
fi

# Dashboard: validate + restart only when dashboard/ (or its deps) changed
DASH_SERVICE="ai-stock-dashboard"
if echo "$CHANGED" | grep -E '^(dashboard/|utils/dashboard_events\.py|requirements\.txt)' >/dev/null 2>&1; then
  log "dashboard paths changed — validate + restart ${DASH_SERVICE} (if installed)"
  if [[ -d "${ROOT}/dashboard" ]]; then
    mapfile -t DASH_PY < <(echo "$CHANGED" | grep -E '^dashboard/.*\.py$' || true)
    if [[ ${#DASH_PY[@]} -gt 0 ]]; then
      "$PYTHON" -m py_compile "${DASH_PY[@]}" || rollback "$PREV_COMMIT" "dashboard py_compile failed"
    fi
    if systemctl list-unit-files "${DASH_SERVICE}.service" 2>/dev/null | grep -q "${DASH_SERVICE}.service"; then
      sudo systemctl restart "${DASH_SERVICE}.service" || log "[WARN] ${DASH_SERVICE} restart failed (non-fatal)"
      sleep 2
      systemctl is-active --quiet "${DASH_SERVICE}.service" && log "${DASH_SERVICE} active" || log "[WARN] ${DASH_SERVICE} not active"
    else
      log "${DASH_SERVICE}.service not installed — skip"
    fi
  fi
fi

SHORT="$(git rev-parse --short HEAD)"
log "[OK] deployed ${SHORT} (was ${PREV_COMMIT:0:7}) restart=${RESTART_DETAIL}"
DEPLOY_NOTIFY_SHORT="$SHORT"
DEPLOY_NOTIFY_PREV="${PREV_COMMIT:0:7}"
DEPLOY_NOTIFY_RESTART_OK=1
DEPLOY_NOTIFY_RESTART_DETAIL="active · systemctl restart 완료"
notify_py success
exit 0
