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

# Telegram via utils.cloud_deploy_notify — never fail the deploy on notify errors.
notify_py() {
  local kind="$1"
  shift || true
  if [[ ! -x "$PYTHON" ]]; then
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
    "$PYTHON" - <<'PY' 2>/dev/null || true
import os
from utils.cloud_deploy_notify import (
    format_deploy_rollback,
    format_deploy_success,
    send_deploy_message,
)

kind = os.environ.get("DEPLOY_NOTIFY_KIND", "")
subjects = [s for s in os.environ.get("DEPLOY_NOTIFY_SUBJECTS", "").split("\n") if s.strip()]
paths = [p for p in os.environ.get("DEPLOY_NOTIFY_PATHS", "").split("\n") if p.strip()]
if kind == "success":
    text = format_deploy_success(
        short=os.environ.get("DEPLOY_NOTIFY_SHORT", ""),
        prev_short=os.environ.get("DEPLOY_NOTIFY_PREV", ""),
        subjects=subjects,
        paths=paths,
        service=os.environ.get("DEPLOY_NOTIFY_SERVICE", "ai-stock"),
        pip_ran=os.environ.get("DEPLOY_NOTIFY_PIP", "0") == "1",
        tests_ran=os.environ.get("DEPLOY_NOTIFY_PYTEST", "0") == "1",
    )
elif kind == "rollback":
    text = format_deploy_rollback(
        reason=os.environ.get("DEPLOY_NOTIFY_REASON", "unknown"),
        restored=os.environ.get("DEPLOY_NOTIFY_PREV", ""),
        attempted_short=os.environ.get("DEPLOY_NOTIFY_ATTEMPTED", ""),
        subjects=subjects,
    )
else:
    raise SystemExit(0)
send_deploy_message(text)
PY
  )
}

rollback() {
  local prev="$1"
  local reason="$2"
  local attempted
  attempted="$(git rev-parse --short HEAD 2>/dev/null || echo "")"
  log "[FAIL] ${reason} — rolling back to ${prev}"
  cd "$ROOT"
  git reset --hard "$prev" || true
  sudo systemctl restart "$SERVICE" || true
  sleep 3
  DEPLOY_NOTIFY_PREV="$prev"
  DEPLOY_NOTIFY_REASON="$reason"
  DEPLOY_NOTIFY_ATTEMPTED="$attempted"
  DEPLOY_NOTIFY_SUBJECTS="${DEPLOY_NOTIFY_SUBJECTS:-}"
  notify_py rollback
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
  log "already up-to-date (${LOCAL}) — no Telegram (skip spam)"
  exit 0
fi

log "pulling origin/${BRANCH} (${LOCAL} -> ${REMOTE})"
git pull --ff-only origin "$BRANCH"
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
if ! sudo systemctl is-active --quiet "$SERVICE"; then
  rollback "$PREV_COMMIT" "service not active after restart"
fi

SHORT="$(git rev-parse --short HEAD)"
log "[OK] deployed ${SHORT} (was ${PREV_COMMIT:0:7})"
DEPLOY_NOTIFY_SHORT="$SHORT"
DEPLOY_NOTIFY_PREV="${PREV_COMMIT:0:7}"
notify_py success
exit 0
