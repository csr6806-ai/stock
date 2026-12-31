"""키움 로그인 표기, 휴장일 토큰 갱신 생략, 개요 수익률.  python -m unittest tests.test_login_holiday_returns"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock


class LoginLabelTest(unittest.TestCase):
    def test_paper_login_says_kiwoom(self) -> None:
        from telegram.commands import login as login_cmd

        mode_cfg = dict(login_cmd._MODE_CONFIG["paper"])
        mode_cfg["app_key"] = "k"
        mode_cfg["app_secret"] = "s"
        with mock.patch.dict(login_cmd._MODE_CONFIG, {"paper": mode_cfg}), mock.patch.object(
            login_cmd, "fn_au10001", return_value={"return_code": 0, "token": "tokentoken", "expires_dt": "x"}
        ), mock.patch("api.ka00001.fn_ka00001_all", return_value=[]), mock.patch(
            "utils.session.set_session"
        ), mock.patch(
            "utils.session.debug_print_session"
        ), mock.patch(
            "trading.holdings_watch.reset_holdings_snapshot"
        ), mock.patch(
            "utils.account_quotes.refresh_account_quotes"
        ), mock.patch(
            "utils.account.get_account_number", return_value="8140626811"
        ), mock.patch(
            "utils.account.get_api_account_number", return_value="81406268"
        ), mock.patch(
            "utils.account.get_trading_mode_label", return_value="모의투자"
        ), mock.patch(
            "utils.account.config_vs_token_account_message", return_value=""
        ), mock.patch(
            "utils.account.account_number_base", return_value="81406268"
        ):
            text = login_cmd.handle_login("paper")
        self.assertTrue(text.startswith("키움 로그인 성공"), msg=text)
        self.assertIn("구분: 모의투자", text)
        self.assertIn("HTS 계좌(8자리): 81406268", text)


class RenewalHolidayTest(unittest.TestCase):
    def test_weekend_and_holiday_skip_renewal(self) -> None:
        from utils.krx_calendar import krx_closed_reason

        self.assertEqual(krx_closed_reason(datetime(2026, 12, 27)), "주말")
        self.assertEqual(krx_closed_reason(datetime(2026, 12, 25)), "성탄절")
        self.assertIsNone(krx_closed_reason(datetime(2026, 12, 24)))


class OverviewReturnTest(unittest.TestCase):
    def test_overview_uses_report_rate_and_external_return(self) -> None:
        from dashboard import data_loader

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "auto_stops.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {
                                "stk_cd": "005930",
                                "stk_nm": "삼성전자",
                                "qty": 2,
                                "status": "held",
                                "entry_price": 70000,
                                "stop_price": 65000,
                                "hard_floor": 64000,
                                "tp1": 75000,
                                "tp2": 80000,
                                "high_water": 76000,
                                "registered_at": "2026-12-01T10:00:00",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (data / "account_quotes.json").write_text(
                json.dumps(
                    {
                        "items": {
                            "005930": {
                                "name": "삼성전자",
                                "qty": 2,
                                "avg_prc": 70000,
                                "cur_prc": 71400,
                                "pl_rt": 2.0,
                            }
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (data / "external_accounts.json").write_text(
                json.dumps(
                    {
                        "accounts": {
                            "한투": {
                                "holdings": [
                                    {
                                        "code": "000660",
                                        "name": "SK하이닉스",
                                        "qty": 1,
                                        "avg_price": 100000,
                                        "current_price": 110000,
                                    }
                                ]
                            }
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (data / "deferred_sells.json").write_text("{}", encoding="utf-8")
            (data / "pending_gap_queue.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(data_loader, "_DATA", data), mock.patch.object(
                data_loader, "_EXTERNAL_SNAPSHOTS", data / "missing.jsonl"
            ):
                payload = data_loader.load_positions()
        by_name = {row["name"]: row for row in payload["positions"]}
        self.assertEqual(by_name["삼성전자"]["pnl_pct"], 2.0)
        self.assertEqual(by_name["삼성전자"]["last_price"], 71400)
        self.assertNotEqual(by_name["삼성전자"]["pnl_pct"], round((76000 - 70000) / 70000 * 100, 2))
        self.assertEqual(by_name["SK하이닉스"]["pnl_pct"], 10.0)
        self.assertEqual(by_name["SK하이닉스"]["last_price"], 110000)
        self.assertNotIn("code", by_name["삼성전자"])

    def test_overview_shows_return_without_quote_file(self) -> None:
        from dashboard import data_loader

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "auto_stops.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {
                                "stk_cd": "005930",
                                "stk_nm": "삼성전자",
                                "qty": 2,
                                "status": "held",
                                "entry_price": 70000,
                                "high_water": 73500,
                                "last_price": 72100,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (data / "external_accounts.json").write_text('{"accounts":{}}', encoding="utf-8")
            with mock.patch.object(data_loader, "_DATA", data):
                payload = data_loader.load_positions()
        row = payload["positions"][0]
        self.assertEqual(row["last_price"], 72100)
        self.assertEqual(row["pnl_pct"], 3.0)
        self.assertFalse(any(str(w).startswith("missing:") for w in str(payload.get("data_warning") or "").split(";")))


class ScheduleClosedDayTest(unittest.TestCase):
    def test_renewal_waits_on_weekend_and_ok_count_includes_wait(self) -> None:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from dashboard.data_loader import evaluate_schedule_health, load_schedules_status

        health = evaluate_schedule_health(
            enabled=True,
            weekday_only=True,
            trading_day_only=True,
            now=datetime(2026, 12, 27, 21, 0, tzinfo=ZoneInfo("Asia/Seoul")),
            slots=["08:55"],
            job={},
            heartbeat_at="2026-12-27T20:59:00+09:00",
        )
        self.assertEqual(health["health"], "weekend_wait")
        status = load_schedules_status()
        summary = status.get("summary") or {}
        waits = sum(1 for row in status.get("items") or [] if row.get("health") == "weekend_wait")
        oks = sum(1 for row in status.get("items") or [] if row.get("health") == "ok")
        failed_waits = sum(
            1
            for row in status.get("items") or []
            if row.get("health") == "weekend_wait" and row.get("last_status") == "error"
        )
        self.assertEqual(int(summary.get("ok_count") or 0), oks + waits - failed_waits)
        issues = sum(
            1
            for row in status.get("items") or []
            if row.get("health") in ("error", "missed", "stale") or row.get("last_status") == "error"
        )
        self.assertEqual(int(summary.get("issue_count") or 0), issues)
        renewal = next(row for row in status.get("items") or [] if row.get("key") == "renewal")
        self.assertIn("거래일", str(renewal.get("schedule_text") or ""))


class QuoteSaveTest(unittest.TestCase):
    def test_save_uses_report_profit_rate(self) -> None:
        from utils.account_quotes import load_account_quotes, save_account_quotes

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "account_quotes.json"
            save_account_quotes(
                {
                    "stk_acnt_evlt_prst": [
                        {
                            "stk_cd": "005930",
                            "stk_nm": "삼성전자",
                            "rmnd_qty": "2",
                            "avg_prc": "70000",
                            "cur_prc": "71400",
                            "pl_rt": "2.00",
                        }
                    ]
                },
                path=path,
            )
            quotes = load_account_quotes(path)
        self.assertEqual(quotes["005930"]["pl_rt"], 2.0)
        self.assertEqual(quotes["005930"]["cur_prc"], 71400)

    def test_concurrent_saves_keep_readable_quotes(self) -> None:
        import threading

        from utils.account_quotes import load_account_quotes, save_account_quotes

        payload = {
            "stk_acnt_evlt_prst": [
                {
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "rmnd_qty": "2",
                    "avg_prc": "70000",
                    "cur_prc": "71400",
                    "pl_rt": "2.00",
                }
            ]
        }
        errors: list[BaseException] = []

        def _save(path: Path) -> None:
            try:
                for _ in range(20):
                    save_account_quotes(payload, path=path)
            except BaseException as exc:  # noqa: BLE001 - 동시 저장 실패를 테스트에 남긴다
                errors.append(exc)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "account_quotes.json"
            workers = [threading.Thread(target=_save, args=(path,)) for _ in range(4)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
            quotes = load_account_quotes(path)
            leftovers = list(Path(tmp).glob("*.tmp"))
        self.assertEqual(errors, [])
        self.assertEqual(quotes["005930"]["cur_prc"], 71400)
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
