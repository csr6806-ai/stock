"""외부 계좌 대시보드 분석·복구 지표. 주문/시세 REST는 호출하지 않는다."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class ExternalRecoveryLoaderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.snap = self.root / "external_snapshots.jsonl"
        self.hist = self.root / "external_advice_history.json"
        from dashboard import data_loader as loader
        from trading import advisor_memory

        self.loader = loader
        self._old_data = loader._DATA
        self._old_snap = loader._EXTERNAL_SNAPSHOTS
        loader._DATA = self.data
        loader._EXTERNAL_SNAPSHOTS = self.snap
        loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        self._old_hist = advisor_memory.history_path()
        advisor_memory.set_history_path(self.hist)

    def tearDown(self) -> None:
        from trading import advisor_memory

        self.loader._DATA = self._old_data
        self.loader._EXTERNAL_SNAPSHOTS = self._old_snap
        self.loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        advisor_memory.set_history_path(self._old_hist)
        self.tmp.cleanup()

    def _write_accounts(self, payload) -> None:
        (self.data / "external_accounts.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_breakeven_math(self) -> None:
        fn = self.loader.breakeven_gain_needed_pct
        self.assertEqual(fn(-20), 25.0)
        self.assertEqual(fn(-50), 100.0)
        self.assertIsNone(fn(-100))
        self.assertEqual(fn(4.2), 0.0)

    def test_snapshot_price_and_playbooks(self) -> None:
        self._write_accounts(
            {
                "accounts": {
                    "삼증": {
                        "holdings": [
                            {"code": "005930", "name": "삼성전자", "qty": 10, "avg_price": 10000, "sector": "반도체"},
                            {"code": "000660", "name": "SK하이닉스", "qty": 10, "avg_price": 10000, "sector": "반도체"},
                        ]
                    },
                    "한투": {
                        "holdings": [
                            {"code": "005930", "name": "삼성전자", "qty": 4, "avg_price": 12000, "sector": "반도체"},
                        ]
                    },
                }
            }
        )
        self.snap.write_text(
            "\n".join(
                [
                    json.dumps({"ts": "2026-12-24T10:00:00", "account": "삼증", "code": "005930", "price": 8000}),
                    json.dumps({"ts": "2026-12-24T10:00:00", "account": "삼증", "code": "000660", "price": 11000}),
                    json.dumps({"ts": "2026-12-24T10:00:00", "account": "한투", "code": "005930", "price": 8000}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.hist.write_text(
            json.dumps(
                {
                    "삼증": [
                        {
                            "ts": "2026-12-24 10:00",
                            "playbook": "OFFSET_PAIR",
                            "bullets": ["수익 종목과 손실 종목을 상계"],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with mock.patch("requests.get", side_effect=AssertionError("broker rest")), mock.patch(
            "requests.post", side_effect=AssertionError("broker rest")
        ):
            out = self.loader.load_external_accounts_analysis("all")
        self.assertEqual(out["price_source"], "snapshot")
        self.assertEqual(out["selected_account"], "all")
        self.assertEqual(len(out["holdings"]), 3)
        loss = next(h for h in out["holdings"] if h["account"] == "삼증" and h["code"] == "005930")
        self.assertEqual(loss["return_pct"], -20.0)
        self.assertEqual(loss["breakeven_gain_needed_pct"], 25.0)
        self.assertTrue(out["cross_duplicates"])
        bundle = out["loss_min_bundle"]
        for key in (
            "enabled",
            "available_playbooks",
            "offset_plans",
            "small_trims",
            "step_trims",
            "rebound_ladders",
            "time_stop_candidates",
            "cross_deoverlaps",
        ):
            self.assertIn(key, bundle)
        self.assertIn("OFFSET_PAIR", out["playbook_labels"])
        self.assertTrue(out["advice_history"]["삼증"])
        only = self.loader.load_external_accounts_analysis("한투")
        self.assertEqual(only["selected_account"], "한투")
        self.assertTrue(all(h["account"] == "한투" for h in only["holdings"]))

    def test_missing_and_corrupt_files_are_safe(self) -> None:
        out = self.loader.load_external_accounts_analysis("all")
        self.assertEqual(out["holdings"], [])
        self.assertTrue(any("external_accounts.json" in w for w in out["warnings"]))
        (self.data / "external_accounts.json").write_text("{bad", encoding="utf-8")
        self.hist.write_text("{bad", encoding="utf-8")
        self.loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        bad = self.loader.load_external_accounts_analysis("없는계좌")
        self.assertEqual(bad["selected_account"], "all")
        self.assertEqual(bad["holdings"], [])
        self.assertTrue(bad["warnings"])

    def test_missing_account_snapshot_uses_same_code_price(self) -> None:
        self._write_accounts(
            {
                "accounts": {
                    "한투": {
                        "holdings": [
                            {"code": "449170", "name": "TIGER KOFR금리액티브(합성)", "qty": 46, "avg_price": 110728.8},
                            {"code": "085660", "name": "차바이오텍", "qty": 97, "avg_price": 8197.42},
                        ]
                    },
                    "삼증": {
                        "holdings": [
                            {"code": "449170", "name": "TIGER KOFR금리액티브(합성)", "qty": 209, "avg_price": 111046.6794},
                        ]
                    },
                }
            }
        )
        self.snap.write_text(
            "\n".join(
                [
                    json.dumps({"ts": "2026-12-24T08:33:04", "account": "한투", "code": "449170", "price": 110700}),
                    json.dumps({"ts": "2026-12-24T16:03:50", "account": "삼증", "code": "449170", "price": 110880}),
                    json.dumps({"ts": "2026-12-24T16:10:00", "account": "한투", "code": "085660", "price": 8300}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        out = self.loader.load_external_accounts_analysis("한투")
        by_code = {h["code"]: h for h in out["holdings"]}
        self.assertEqual(by_code["449170"]["price_source"], "snapshot")
        self.assertEqual(by_code["449170"]["current_price"], 110880)
        self.assertEqual(by_code["449170"]["pnl_krw"], int(round((110880 - 110728.8) * 46)))
        self.assertEqual(by_code["085660"]["price_source"], "snapshot")
        self.assertEqual(by_code["085660"]["current_price"], 8300)
        self.assertNotEqual(out["price_source"], "avg_price_fallback")

        self.snap.write_text(
            json.dumps({"ts": "2026-12-24T16:03:50", "account": "삼증", "code": "449170", "price": 110880}) + "\n",
            encoding="utf-8",
        )
        self.loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        only_shared = self.loader.load_external_accounts_analysis("한투")
        shared = {h["code"]: h for h in only_shared["holdings"]}
        self.assertEqual(shared["449170"]["current_price"], 110880)
        self.assertEqual(shared["449170"]["price_source"], "snapshot")
        self.assertEqual(shared["085660"]["price_source"], "avg_price_fallback")

    def test_hantu_cash_snapshot_is_not_shown_on_dashboard(self) -> None:
        self._write_accounts(
            {
                "accounts": {
                    "한투": {
                        "holdings": [
                            {"code": "085660", "name": "차바이오텍", "qty": 1, "avg_price": 8000, "current_price": 8300}
                        ],
                        "cash": {
                            "label": "금융상품",
                            "account_no": "72725830-21",
                            "deposit_krw": 7036283,
                            "withdrawable_krw": 22422704,
                            "total_asset_krw": 22422704,
                            "as_of": "2026-12-24T16:18:00",
                        },
                    },
                    "삼증": {
                        "holdings": [
                            {"code": "005930", "name": "삼성전자", "qty": 1, "avg_price": 70000, "current_price": 71000}
                        ]
                    },
                }
            }
        )
        self.loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        all_view = self.loader.load_external_accounts_analysis("all")
        self.assertNotIn("cash", all_view)
        self.assertEqual(all_view["summary"]["total_cost_krw"], 78000)
        self.assertEqual(all_view["summary"]["total_eval_krw"], 79300)
        hantu = self.loader.load_external_accounts_analysis("한투")
        self.assertNotIn("cash", hantu)
        self.assertNotIn("72725830-21", str(hantu))
        samsung = self.loader.load_external_accounts_analysis("삼증")
        self.assertNotIn("cash", samsung)

    def test_holding_field_fallback_without_snapshot(self) -> None:
        self._write_accounts(
            {
                "accounts": {
                    "삼증": {
                        "holdings": [
                            {
                                "code": "035720",
                                "name": "카카오",
                                "qty": 2,
                                "avg_price": 50000,
                                "current_price": 40000,
                            }
                        ]
                    }
                }
            }
        )
        out = self.loader.load_external_accounts_analysis("삼증")
        self.assertEqual(out["price_source"], "holding_field")
        self.assertEqual(out["holdings"][0]["current_price"], 40000)

    def test_sector_lookup_and_short_names(self) -> None:
        (self.data / "stock_name_index.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "updated_at": 1,
                    "entries": [
                        {"code": "005930", "name": "삼성전자", "sector": "전기/전자"},
                        {"code": "449170", "name": "TIGER KOFR금리액티브(합성)", "sector": ""},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (self.data / "sector_map.json").write_text(
            json.dumps({"overrides": {"196170": "제약"}}, ensure_ascii=False),
            encoding="utf-8",
        )
        self._write_accounts(
            {
                "accounts": {
                    "한투": {
                        "holdings": [
                            {"code": "005930", "name": "삼성전자", "qty": 1, "avg_price": 10000, "current_price": 9000},
                            {"code": "449170", "name": "TIGER KOFR금리액티브(합성)", "qty": 2, "avg_price": 100000, "current_price": 110000},
                            {"code": "196170", "name": "알테오젠", "qty": 1, "avg_price": 300000, "current_price": 180000},
                            {"code": "0092B0", "name": "SOL 한국원자력SMR", "qty": 1, "avg_price": 15000, "current_price": 14000},
                        ]
                    }
                }
            }
        )
        self.loader._EXT_CACHE.update({"key": None, "at": 0.0, "payload": None})
        out = self.loader.load_external_accounts_analysis("한투")
        by_code = {h["code"]: h for h in out["holdings"]}
        self.assertEqual(by_code["005930"]["sector"], "전기/전자")
        self.assertEqual(by_code["449170"]["sector"], "금리")
        self.assertEqual(by_code["449170"]["short_name"], "KOFR")
        self.assertLessEqual(len(by_code["449170"]["short_name"]), 5)
        self.assertEqual(by_code["196170"]["sector"], "제약")
        self.assertEqual(by_code["0092B0"]["sector"], "원자력")
        sectors = {row["sector"] for row in out["sector_breakdown"]}
        self.assertEqual(sectors, {"전기/전자", "금리", "원자력", "제약"})
        self.assertNotIn("ETF", sectors)
        self.assertNotIn("미분류", sectors)
        rate = next(row for row in out["sector_breakdown"] if row["sector"] == "금리")
        self.assertEqual(rate["holdings"][0]["code"], "449170")
        self.assertEqual(self.loader.short_holding_name("삼성에스디에스"), "삼성에스디")
        self.assertEqual(self.loader._etf_theme_sector("TIGER 반도체TOP10"), "반도체")
        self.assertEqual(self.loader._etf_theme_sector("KODEX 은선물(H)"), "은")
        self.assertEqual(self.loader._etf_theme_sector("ACE KRX금현물"), "금")

    def test_empty_ledger_recovers_latest_snapshot_holdings(self) -> None:
        self._write_accounts({"version": 1, "accounts": {}})
        self.snap.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "ts": "2026-12-25T02:15:33",
                            "account": "한투",
                            "code": "035720",
                            "name": "카카오",
                            "price": 31700,
                            "qty": 881,
                            "avg": 37770,
                        }
                    ),
                    json.dumps(
                        {
                            "ts": "2026-12-25T02:15:33",
                            "account": "한투",
                            "code": "000250",
                            "name": "삼천당제약",
                            "price": 215000,
                            "qty": 5,
                            "avg": 197700,
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        out = self.loader.load_external_accounts_analysis("all")
        names = sorted(h["name"] for h in out["holdings"])
        self.assertEqual(names, ["삼천당제약", "카카오"])
        self.assertEqual(out["price_source"], "snapshot")
        self.assertIn("external_snapshot:ledger_empty", out["warnings"])
        self.assertFalse(any("external_advice_history.json" in w for w in out["warnings"]))
        positions = self.loader.load_positions()
        external = [p for p in positions["positions"] if str(p.get("source") or "").startswith("external:")]
        self.assertEqual(sorted(p["name"] for p in external), ["삼천당제약", "카카오"])
        self.assertIn("external_snapshot:ledger_empty", positions["data_warning"])
        samsung = self.loader.load_external_accounts_analysis("삼증")
        self.assertEqual(samsung["holdings"], [])
        self.assertNotIn("external_snapshot:ledger_empty", samsung["warnings"])
        self.assertEqual(samsung["price_source_label"], "보유 없음")
        hantu = self.loader.load_external_accounts_analysis("한투")
        self.assertIn("external_snapshot:ledger_empty", hantu["warnings"])

    def test_ledger_holdings_are_not_replaced_by_snapshot_only_codes(self) -> None:
        self._write_accounts(
            {
                "accounts": {
                    "한투": {
                        "holdings": [
                            {"code": "035720", "name": "카카오", "qty": 10, "avg_price": 40000},
                        ]
                    }
                }
            }
        )
        self.snap.write_text(
            json.dumps(
                {
                    "ts": "2026-12-25T02:15:33",
                    "account": "한투",
                    "code": "000250",
                    "name": "삼천당제약",
                    "price": 215000,
                    "qty": 5,
                    "avg": 197700,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        out = self.loader.load_external_accounts_analysis("한투")
        self.assertEqual([h["name"] for h in out["holdings"]], ["카카오"])
        self.assertNotIn("external_snapshot:ledger_empty", out["warnings"])

    def test_mixed_price_sources_are_not_collapsed(self) -> None:
        self._write_accounts(
            {
                "accounts": {
                    "한투": {
                        "holdings": [
                            {"code": "035720", "name": "카카오", "qty": 10, "avg_price": 40000},
                            {
                                "code": "005930",
                                "name": "삼성전자",
                                "qty": 3,
                                "avg_price": 70000,
                                "current_price": 71400,
                            },
                        ]
                    }
                }
            }
        )
        self.snap.write_text(
            json.dumps(
                {
                    "ts": "2026-12-25T02:15:33",
                    "account": "한투",
                    "code": "035720",
                    "name": "카카오",
                    "price": 31700,
                    "qty": 10,
                    "avg": 40000,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        out = self.loader.load_external_accounts_analysis("한투")
        self.assertEqual(out["price_source"], "mixed_snapshot_holding")
        self.assertEqual(out["price_source_label"], "최신 스냅샷과 보유장부 기록가")


class ExternalRecoveryApiTest(unittest.TestCase):
    def setUp(self) -> None:
        from dashboard import auth

        self.auth = auth
        self.username = "dashuser"
        self.password = "correct-horse-battery"
        self.env = mock.patch.dict(
            "os.environ",
            {
                "DASHBOARD_USERNAME": self.username,
                "DASHBOARD_PASSWORD_HASH": auth.hash_password(self.password),
                "DASHBOARD_SECRET_KEY": "test-secret-key-not-for-prod",
            },
            clear=False,
        )
        self.env.start()
        auth._fail_log.clear()
        from fastapi.testclient import TestClient
        from dashboard.app import app

        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.env.stop()
        self.auth._fail_log.clear()

    def _login(self) -> None:
        res = self.client.post(
            "/login",
            data={"username": self.username, "password": self.password},
            follow_redirects=False,
        )
        self.assertIn(res.status_code, (302, 303))

    def test_auth_and_schema(self) -> None:
        denied = self.client.get("/api/external-accounts")
        self.assertEqual(denied.status_code, 401)
        self._login()
        for account in ("all", "삼증", "한투"):
            res = self.client.get("/api/external-accounts", params={"account": account})
            self.assertEqual(res.status_code, 200)
            body = res.json()
            for key in (
                "as_of",
                "price_source",
                "selected_account",
                "accounts",
                "fee_tax_pct",
                "summary",
                "holdings",
                "sector_breakdown",
                "cross_duplicates",
                "loss_min_bundle",
                "playbook_labels",
                "advice_history",
                "warnings",
            ):
                self.assertIn(key, body)

    def test_template_has_tab_simulator_and_escape(self) -> None:
        html = (ROOT / "dashboard" / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="external"', html)
        self.assertIn("외부계좌(삼증·한투)", html)
        self.assertNotIn("복구 시뮬레이터", html)
        self.assertNotIn("시뮬레이션 전용(주문 미실행)", html)
        self.assertNotIn('id="timeModeBtn"', html)
        self.assertNotIn('id="densityBtn"', html)
        self.assertIn('id="navMenuBtn"', html)
        self.assertIn('data-tab="history"', html)
        self.assertIn("고도화 이력", html)
        self.assertIn('data-tab="password"', html)
        self.assertIn("비밀번호 변경", html)
        self.assertIn("/account/password", html)
        self.assertIn("/api/enhancement-history", html)
        self.assertIn("function escapeHtml", html)
        self.assertIn("/api/external-accounts", html)
        self.assertIn("id=\"extPnlBars\"", html)
        self.assertIn("id=\"extSectorBars\"", html)
        self.assertIn("손실 합계", html)
        self.assertIn("총 매수금액", html)
        self.assertIn("개요 · 자동매매", html)
        self.assertIn("매매복기 · 자동매매", html)
        self.assertIn("분석 · 자동매매", html)
        self.assertNotIn("id=\"extCashCard\"", html)
        self.assertNotIn("한투 현금", html)
        self.assertNotIn("계좌 총자산", html)
        self.assertIn("id=\"analyticsLoading\"", html)
        self.assertIn("분석 데이터를 불러오는 중", html)
        self.assertIn("function fmtPosSource", html)
        self.assertIn("id=\"reviewLoading\"", html)
        self.assertIn("매매복기 데이터를 불러오는 중", html)
        self.assertNotIn("id=\"hdrMoreBtn\"", html)
        self.assertIn("REVIEW_DAYS=[1,3,7,30,60]", html)
        self.assertIn("스탑 감시", html)
        self.assertIn("id=\"extHoldCards\"", html)
        self.assertIn("mobile-bottom-spacer", html)
        self.assertIn("height:calc(6.6rem", html)
        self.assertIn("function shortHoldName", html)
        self.assertIn("ext-sector-btn", html)
        self.assertIn("섹터를 누르면 해당 종목이 열립니다.", html)
        self.assertNotIn("주문 실행", html)
        self.assertIn("소진 ${buy.exhausted||0}", html)
        self.assertIn("실행 ${deferred.executed||0}", html)


if __name__ == "__main__":
    unittest.main()
