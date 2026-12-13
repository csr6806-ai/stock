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

for arg in "$@"; do
  case "$arg" in
    --force|-f) FORCE=1 ;;
  esac
done

log() { echo "[cloud_update] $*"; }

notify() {
  # Optional Telegram notice (emoji-free). Never fail the deploy on notify errors.
  local msg="$1"
  if [[ ! -x "$PYTHON" ]]; then
    return 0
  fi
  (
    cd "$ROOT" || exit 0
    DEPLOY_NOTIFY_MSG="$msg" "$PYTHON" - <<'PY' 2>/dev/null || true
import os
msg = os.environ.get("DEPLOY_NOTIFY_MSG", "")
if not msg:
    raise SystemExit(0)
try:
    from telegram.tel_send import send_message
    send_message(msg)
except Exception:
    pass
PY
  )
}

rollback() {
  local prev="$1"
  local reason="$2"
  log "[FAIL] ${reason} — rolling back to ${prev}"
  cd "$ROOT"
  git reset --hard "$prev" || true
  sudo systemctl restart "$SERVICE" || true
  sleep 3
  notify "$(printf '%s\n%s\n%s\n%s\n%s' \
    '====================' \
    '[1] 클라우드 배포 롤백' \
    "* 사유: ${reason}" \
    "* 복원 커밋: ${prev}" \
    '====================')"
  log "[FAIL] Rolled back to ${prev}"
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

git fetch origin "$BRANCH"

LOCAL="$(git rev-parse HEAD)"
REMOTE="$(git rev-parse "origin/${BRANCH}")"
if [[ "$LOCAL" == "$REMOTE" && "$FORCE" -eq 0 ]]; then
  log "already up-to-date (${LOCAL})"
  exit 0
fi

log "pulling origin/${BRANCH} (${LOCAL} -> ${REMOTE})"
git pull --ff-only origin "$BRANCH"
NEW_COMMIT="$(git rev-parse HEAD)"

CHANGED="$(git diff --name-only "$PREV_COMMIT" HEAD || true)"
log "changed files:"$'\n'"${CHANGED}"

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
else
  log "pytest not installed — skip"
fi

log "restart ${SERVICE}"
if ! sudo systemctl restart "$SERVICE"; then
  rollback "$PREV_COMMIT" "systemctl restart failed"
fi
sleep 5
if ! sudo systemctl is-active --quiet "$SERVICE"; then
  rollback "$PREV_COMMIT" "service not active after restart"
fi

SHORT="$(git rev-parse --short HEAD)"
log "[OK] deployed ${SHORT} (was ${PREV_COMMIT:0:7})"
notify "$(printf '%s\n%s\n%s\n%s\n%s' \
  '====================' \
  '[1] 클라우드 배포 완료' \
  "* 커밋: ${SHORT}" \
  "* 이전: ${PREV_COMMIT:0:7}" \
  '====================')"
exit 0
