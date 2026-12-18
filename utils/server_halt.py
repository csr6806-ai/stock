"""클라우드(Oracle) 봇 완전 정지 플래그.

`power off` 는 프로세스만 끝내고, systemd Restart / autodeploy(30초)가 다시 띄울 수 있다.
`halt` 는 플래그를 남기고 ai-stock·autodeploy 타이머를 멈춰 재기동을 막는다.
로컬 PC로 전환할 때 사용한다.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLAG_PATH = ROOT / "config" / "data" / "server_halt.flag"

_SERVICES = (
    "ai-stock-autodeploy.timer",
    "ai-stock.service",
    "ai-stock-dashboard.service",
)


def is_halted() -> bool:
    return FLAG_PATH.is_file()


def halt_info() -> dict | None:
    if not FLAG_PATH.is_file():
        return None
    try:
        return json.loads(FLAG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"at": "", "reason": "flag", "by": ""}


def set_halt(*, reason: str = "telegram halt", by: str = "telegram") -> Path:
    FLAG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "reason": str(reason or "halt")[:120],
        "by": str(by or "")[:40],
    }
    FLAG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return FLAG_PATH


def clear_halt() -> bool:
    if not FLAG_PATH.is_file():
        return False
    FLAG_PATH.unlink(missing_ok=True)
    return True


def _systemctl(args: list[str]) -> tuple[bool, str]:
    cmd = ["sudo", "-n", "systemctl", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return False, "systemctl 없음 (로컬/비 systemd 환경)"
    except subprocess.TimeoutExpired:
        return False, "systemctl 시간 초과"
    except Exception as exc:
        return False, str(exc)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        return False, out or f"exit {proc.returncode}"
    return True, out or "ok"


def stop_cloud_units() -> list[str]:
    """autodeploy 타이머·봇·대시보드 정지. 가능한 것만 시도."""
    lines: list[str] = []
    for unit in _SERVICES:
        ok, detail = _systemctl(["stop", unit])
        if ok:
            lines.append(f"stop {unit}: ok")
        else:
            # 미설치 유닛은 무시
            if "not found" in detail.lower() or "not loaded" in detail.lower():
                lines.append(f"stop {unit}: skip (미설치)")
            else:
                lines.append(f"stop {unit}: {detail[:160]}")
    return lines


def start_cloud_units() -> list[str]:
    """봇·autodeploy 타이머 재개 (대시보드는 설치돼 있으면 기동)."""
    lines: list[str] = []
    order = (
        "ai-stock.service",
        "ai-stock-dashboard.service",
        "ai-stock-autodeploy.timer",
    )
    for unit in order:
        # timer 는 enable --now 가 안전
        args = ["enable", "--now", unit] if unit.endswith(".timer") else ["start", unit]
        ok, detail = _systemctl(args)
        if ok:
            lines.append(f"{' '.join(args)}: ok")
        else:
            if "not found" in detail.lower() or "not loaded" in detail.lower():
                lines.append(f"{unit}: skip (미설치)")
            else:
                lines.append(f"{unit}: {detail[:160]}")
    return lines
