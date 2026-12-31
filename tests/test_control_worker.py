"""원격 제어 워커 — 허용 목록·만료·일시정지·실패 시 미실행."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from utils import control_worker as cw


class _MemoryStore(cw.CommandStore):
    def __init__(self, rows: list[dict] | None = None, *, fail: bool = False) -> None:
        self.rows = {str(row["id"]): dict(row) for row in (rows or [])}
        self.fail = fail

    def list_pending(self, *, limit: int = 5) -> list[dict]:
        if self.fail:
            raise RuntimeError("db down")
        pending = [row for row in self.rows.values() if row.get("status") == "PENDING"]
        pending.sort(key=lambda row: str(row.get("created_at") or ""))
        return pending[:limit]

    def update(self, command_id: str, fields: dict, *, expected_status: str | None = None) -> bool:
        if self.fail:
            raise RuntimeError("db down")
        row = self.rows.get(command_id)
        if row is None:
            return False
        if expected_status and row.get("status") != expected_status:
            return False
        row.update(fields)
        return True


def _row(command_id: str, kind: str, *, expires_in_sec: int = 300) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "id": command_id,
        "command_type": kind,
        "status": "PENDING",
        "requested_by": "web_admin",
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=expires_in_sec)).isoformat(),
    }


class ControlWorkerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.flags = Path(self.tmp.name) / "runtime_flags.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rejects_unknown_command(self) -> None:
        store = _MemoryStore([_row("1", "DROP_TABLE")])
        notes: list[str] = []
        out = cw.process_once(store=store, notify=notes.append, flags_file=self.flags)
        self.assertTrue(out["ok"])
        self.assertEqual(store.rows["1"]["status"], "FAILED")
        self.assertEqual(notes, [])

    def test_expired_pending_marked_expired_without_execute(self) -> None:
        store = _MemoryStore([_row("2", "PAUSE_AUTO_BUY", expires_in_sec=-10)])
        ran: list[str] = []
        out = cw.process_once(
            store=store,
            executor=lambda kind: ran.append(kind) or (True, "ran"),
            notify=lambda _msg: None,
            flags_file=self.flags,
        )
        self.assertEqual(out["expired"], 1)
        self.assertEqual(store.rows["2"]["status"], "EXPIRED")
        self.assertEqual(ran, [])

    def test_pause_resume_and_emergency_toggle_flags(self) -> None:
        ok, msg = cw.execute_command("PAUSE_AUTO_BUY", flags_file=self.flags)
        self.assertTrue(ok)
        self.assertIn("일시정지", msg)
        self.assertTrue(cw.auto_buy_paused(self.flags))
        ok, _msg = cw.execute_command("RESUME_AUTO_BUY", flags_file=self.flags)
        self.assertTrue(ok)
        self.assertFalse(cw.auto_buy_paused(self.flags))
        with mock.patch.object(cw, "_cancel_pending_buys", return_value="미체결 매수 취소 0건"):
            ok, msg = cw.execute_command("EMERGENCY_STOP", flags_file=self.flags)
        self.assertTrue(ok)
        self.assertIn("보유 종목은 유지", msg)
        flags = json.loads(self.flags.read_text(encoding="utf-8"))
        self.assertTrue(flags["auto_buy_paused"])
        self.assertTrue(flags["emergency_stop"])

    def test_db_error_fail_closed(self) -> None:
        store = _MemoryStore([_row("3", "PAUSE_AUTO_BUY")], fail=True)
        ran: list[str] = []
        out = cw.process_once(
            store=store,
            executor=lambda kind: ran.append(kind) or (True, "ran"),
            flags_file=self.flags,
        )
        self.assertFalse(out["ok"])
        self.assertEqual(ran, [])
        self.assertFalse(self.flags.exists())

    def test_telegram_notice_has_no_emoji(self) -> None:
        text = cw.format_command_notice(
            "PAUSE_AUTO_BUY",
            "DONE",
            "web_admin",
            "자동매매 신규 진입 일시정지 플래그 활성화",
        )
        self.assertIn("[1] 원격 제어 명령 실행 완료", text)
        self.assertIn("* 명령: PAUSE_AUTO_BUY", text)
        self.assertFalse(cw._has_emoji(text))
        store = _MemoryStore([_row("4", "SYNC_NOW")])
        notes: list[str] = []
        cw.process_once(
            store=store,
            executor=lambda _kind: (True, "스냅샷 동기화 완료"),
            notify=notes.append,
            flags_file=self.flags,
        )
        self.assertEqual(len(notes), 1)
        self.assertFalse(cw._has_emoji(notes[0]))
        self.assertEqual(store.rows["4"]["status"], "DONE")

    def test_remote_pick_failure_is_not_marked_done(self) -> None:
        with mock.patch(
            "telegram.commands.pick_cmd.execute_pick",
            return_value=(False, "로그인이 필요합니다"),
        ), mock.patch(
            "utils.control_worker.control_settings",
            return_value={"allow_remote_pick": True},
        ):
            ok, msg = cw.execute_command("RUN_PICK", flags_file=self.flags)
        self.assertFalse(ok)
        self.assertIn("로그인", msg)


if __name__ == "__main__":
    unittest.main()
