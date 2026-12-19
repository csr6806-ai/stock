"""한투 매수 경로 entry_guard · portfolio_risk · fail-closed 단위 테스트."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from trading.entry_guard import SOURCE_AUTO, check_entry_from_snapshot
from trading.portfolio_manager import Portfolio, Position
from utils import settings as st


def _daily_up(pct: float = 9.0, base: int = 10000) -> pd.DataFrame:
    """전일 종가 base, 오늘 시가·종가 = base*(1+pct/100) — 추격 차단용."""
    today = pd.Timestamp.now().strftime("%Y%m%d")
    prev = (pd.Timestamp.now() - pd.Timedelta(days=1)).strftime("%Y%m%d")
    close = int(base * (1 + pct / 100))
    rows = []
    for i in range(30):
        d = (pd.Timestamp.now() - pd.Timedelta(days=35 - i)).strftime("%Y%m%d")
        rows.append(
            {"date": d, "open": base, "high": base + 100, "low": base - 100, "close": base, "volume": 1e6, "trade_value": 500}
        )
    rows.append(
        {"date": prev, "open": base, "high": base + 50, "low": base - 50, "close": base, "volume": 1e6, "trade_value": 500}
    )
    rows.append(
        {
            "date": today,
            "open": close,
            "high": close + 50,
            "low": close - 50,
            "close": close,
            "volume": 1e6,
            "trade_value": 500,
        }
    )
    return pd.DataFrame(rows)


class CheckEntrySnapshotTest(unittest.TestCase):
    def test_chase_hard_blocks(self) -> None:
        from trading.entry_guard import check_chase, soften_auto_guard

        daily = _daily_up(9.0, 10000)
        price = int(daily.iloc[-1]["close"])
        now = pd.Timestamp.now().replace(hour=11, minute=0).to_pydatetime()
        cfg = {
            **st.get_entry_guard(),
            "enabled": True,
            "auto_soften": True,
            "max_change_pct": 8.0,
            "chase_hard_pct": 8.0,
            "gap_pct": 4.0,
            "gap_wait_until": "10:00",
        }
        chase = check_chase(daily, None, price, now, cfg)
        self.assertFalse(chase.ok)
        self.assertTrue(chase.severe)
        # severe 추격은 auto_soften 후에도 차단 유지
        result = check_entry_from_snapshot(
            "005930",
            price,
            10,
            source=SOURCE_AUTO,
            name="삼성전자",
            daily=daily,
            minutes=[{"tm": "110000", "open": price, "high": price, "low": price, "close": price, "volume": 1000}],
            strength=[110.0],
            book=mock.Mock(
                empty=False,
                best_ask=price + 100,
                best_bid=price,
                ask_amount=lambda n: 1e12,
                bid_amount=lambda n: 1e12,
            ),
            now=now,
            fail_closed=False,
        )
        result.checks = [c for c in result.checks if c.key != "chase"] + [chase]
        soften_auto_guard(result, cfg)
        self.assertEqual(result.verdict, "block")
        self.assertTrue(any(c.key == "chase" and c.ok is False for c in result.checks))

    def test_rr_below_min_blocks(self) -> None:
        from trading.entry_guard import check_plan

        cfg = {
            **st.get_entry_guard(),
            "min_rr": 2.0,
            "rr_hard_min": 1.5,
            "rr_strict": True,
            "auto_soften": True,
            "near_miss_soften": False,
            "cost_buffer_pct": 0.3,
        }
        # 추격 중 + 실질 RR < rr_hard_min 이어도 자동 계획필터는 SKIP 없이 ½ soft
        plan = {"entry": 10000, "stop": 9000, "target": 11450}
        chk = check_plan(plan, 10050, cfg, atr_pct=5.0, upper=13000, code="005930", name="삼성", auto=True)
        self.assertTrue(chk.ok)
        self.assertTrue(chk.soft)
        self.assertIn("계획차단해제", chk.detail)
        self.assertIsNotNone(chk.rr_report)
        self.assertLess(float(chk.rr_report.net_rr), 1.5)

    def test_fail_closed_blocks_on_quote_error(self) -> None:
        result = check_entry_from_snapshot(
            "005930",
            0,
            10,
            source=SOURCE_AUTO,
            fail_closed=True,
            fetch_errors={"daily": "빈 응답"},
        )
        self.assertEqual(result.verdict, "block")
        self.assertTrue(any("시세 조회 실패" in (c.detail or "") for c in result.checks))


class SectorRiskTest(unittest.TestCase):
    def test_sector_overcrowd_rejects(self) -> None:
        from trading.portfolio_risk import ACTION_REJECT, PortfolioRiskManager

        positions = {
            f"{i:06d}": Position(f"{i:06d}", f"종목{i}", 10, 10000, 10000, 100_000, 100_000)
            for i in range(1, 5)
        }
        pf = Portfolio(deposit=10_000_000, total_purchase=400_000, positions=positions)
        mgr = PortfolioRiskManager(
            {
                "enabled": True,
                "sector_max_count": 3,
                "sector_count_enforce_above_pct": 0.0,
                "sector_hard_pct": 30.0,
                "sector_soft_pct": 20.0,
                "sector_soft2_pct": 25.0,
                "equity_bear_pct": 40.0,
                "equity_neutral_pct": 70.0,
                "equity_bull_pct": 90.0,
                "bear_max_score": -10,
                "bull_min_score": 10,
                "include_external_accounts": False,
            },
            sector_of=lambda c: "반도체",
            market_of=lambda c: "0",
        )
        decision = mgr.evaluate_buy(pf, "009999", 100_000, markets={}, name="신규")
        self.assertEqual(decision.action, ACTION_REJECT)
        self.assertTrue(decision.rejected)


class KisGateEvaluateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        src = Path(__file__).resolve().parent.parent / "config" / "data" / "settings-default.json"
        default = root / "settings-default.json"
        settings = root / "settings.json"
        shutil.copy(src, default)
        self._st = mock.patch.multiple(st, DEFAULT_FILE=default, SETTINGS_FILE=settings)
        self._st.start()
        st.bootstrap_json(settings, json.loads(default.read_text(encoding="utf-8")))

    def tearDown(self) -> None:
        self._st.stop()
        self._tmp.cleanup()

    def test_evaluate_blocks_when_guard_blocks(self) -> None:
        from kis.kis_adapter import KisGuardSnapshot
        from kis.kis_buy_guards import evaluate_kis_buy_gates

        snap = KisGuardSnapshot(code="005930", name="삼성전자", price=70000, upper=91000)
        snap.errors["daily"] = "조회 실패"
        with mock.patch("kis.kis_buy_guards.build_guard_snapshot", return_value=snap):
            out = evaluate_kis_buy_gates(
                "005930",
                "삼성전자",
                price=70000,
                qty=10,
                alloc=700_000,
                portfolio=Portfolio(deposit=10_000_000, total_purchase=0, positions={}),
                pending=[],
                markets={},
                snap=snap,
            )
        self.assertTrue(out.blocked)
        self.assertEqual(out.guard_status, "block")
        self.assertIn("시세", out.guard_detail)

    def test_settings_key_fallback(self) -> None:
        data = json.loads(st.SETTINGS_FILE.read_text(encoding="utf-8"))
        kis = data.setdefault("kis", {})
        for k in ("enforce_entry_guard", "enforce_portfolio_risk", "guard_fail_closed"):
            kis.pop(k, None)
        # default 파일에서도 제거
        def_data = json.loads(st.DEFAULT_FILE.read_text(encoding="utf-8"))
        for k in ("enforce_entry_guard", "enforce_portfolio_risk", "guard_fail_closed"):
            def_data.get("kis", {}).pop(k, None)
        st.DEFAULT_FILE.write_text(json.dumps(def_data, ensure_ascii=False), encoding="utf-8")
        st.SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        cfg = st.get_kis()
        self.assertTrue(cfg["enforce_entry_guard"])
        self.assertTrue(cfg["enforce_portfolio_risk"])
        self.assertTrue(cfg["guard_fail_closed"])

    def test_report_format_no_emoji(self) -> None:
        from kis.kis_auto_buy import KisAutoBuyResult, KisBuyRow, format_auto_buy_report

        res = KisAutoBuyResult(
            budget=1_000_000,
            deposit=2_000_000,
            cond_seq="1",
            rows=[
                KisBuyRow(
                    "005930",
                    "삼성전자",
                    70,
                    qty=5,
                    price=70000,
                    ord_no="ORD1",
                    guard_status="soft",
                    scale=0.5,
                    rr=2.1,
                    guard_detail="근접완화 손익비 ×0.5",
                ),
                KisBuyRow(
                    "000660",
                    "SK하이닉스",
                    65,
                    skip="가드 차단 — 손익비 1.45 < 2.00",
                    guard_status="block",
                    guard_detail="손익비 1.45 < 2.00 / 추격 상한 초과",
                ),
            ],
        )
        text = format_auto_buy_report(res)
        self.assertIn("[1] 한투(KIS) 자동매수 및 공통 가드 결과", text)
        self.assertIn("가드 차단", text)
        self.assertIn("공통 진입 가드", text)
        self.assertNotIn("미연동", text)
        self.assertNotIn("🚨", text)


if __name__ == "__main__":
    unittest.main()
