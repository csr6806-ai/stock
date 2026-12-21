"""매매 서킷브레이커 판정·주문 차단 검증.  python -m unittest tests.test_safety_guard"""

import logging
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading import safety_guard as sg

CFG = {
    "enabled": True,
    "daily_loss_pct": 3.0,
    "loss_streak": 3,
    "loss_streak_pause_min": 120,
    "warmup_trades": 2,
    "warmup_scale": 0.5,
    "index_drop_pct": -2.0,
    "index_drop_any_pct": -3.0,
    "stock_surge_pct": 15.0,
    "upper_limit_pct": 97.0,
    "vi_cooldown_min": 10,
    "max_daily_buys": 20,
    "max_daily_buy_pct": 50.0,
}
NOW = datetime(2026, 10, 19, 10, 30, 0)


def _market(kr_name: str, change: float) -> SimpleNamespace:
    return SimpleNamespace(kr_name=kr_name, change_pct=change)


class PureCheckTest(unittest.TestCase):
    def test_daily_loss(self) -> None:
        self.assertTrue(sg.check_daily_loss(-200_000, 10_000_000, CFG).ok)
        self.assertFalse(sg.check_daily_loss(-300_000, 10_000_000, CFG).ok)
        unknown = sg.check_daily_loss(None, 10_000_000, CFG)
        self.assertIsNone(unknown.ok)
        self.assertTrue(unknown.blocking)  # fail-closed

    def test_loss_streak_pause_and_resume(self) -> None:
        last = NOW - timedelta(minutes=30)
        results = [{"loss": True, "at": (last - timedelta(minutes=i)).isoformat()} for i in (2, 1, 0)]
        check, resume = sg.check_loss_streak(results, "", NOW, CFG)
        self.assertFalse(check.ok)
        self.assertFalse(resume)
        check, resume = sg.check_loss_streak(results, "", NOW + timedelta(hours=2), CFG)
        self.assertTrue(check.ok)
        self.assertTrue(resume)

    def test_loss_streak_broken_by_win(self) -> None:
        results = [{"loss": True, "at": "a"}, {"loss": False, "at": "b"}, {"loss": True, "at": "c"}]
        self.assertEqual(sg.loss_streak(results)[0], 1)

    def test_index_crash(self) -> None:
        markets = {"0": _market("코스피", -1.0), "10": _market("코스닥", -2.5)}
        self.assertFalse(sg.check_index_crash(markets, "10", CFG).ok)  # 소속 시장 -2.5 ≤ -2
        self.assertTrue(sg.check_index_crash(markets, "0", CFG).ok)  # 타 시장은 -3% 기준
        self.assertTrue(sg.check_index_crash({}, "0", CFG).blocking)

    def test_stock_abnormal(self) -> None:
        self.assertFalse(sg.check_suspended({"audit": "거래정지"}, 10_000).ok)
        self.assertFalse(sg.check_suspended({"warning": "2"}, 10_000).ok)
        self.assertTrue(sg.check_suspended({}, 10_000).ok)
        self.assertFalse(sg.check_surge(16.0, CFG).ok)
        self.assertTrue(sg.check_surge(5.0, CFG).ok)
        self.assertFalse(sg.check_upper_limit(13_000, 13_000, CFG).ok)
        self.assertFalse(sg.check_upper_limit(None, None, CFG).blocking)  # 상한가 미확인은 통과

    def test_vi(self) -> None:
        active = [{"trde_cntr_proc_time": "102500", "virelis_time": "102700", "viaplc_tp": "동적"}]
        self.assertFalse(sg.check_vi(active, NOW, CFG).ok)  # 해제 3분 후 (10분 이내)
        old = [{"trde_cntr_proc_time": "090500", "virelis_time": "090700", "viaplc_tp": "정적"}]
        self.assertTrue(sg.check_vi(old, NOW, CFG).ok)
        self.assertFalse(sg.check_vi(None, NOW, CFG).blocking)

    def test_order_limit(self) -> None:
        self.assertFalse(sg.check_order_limit({"buys": 20, "buy_amount": 0}, 1, 10_000_000, CFG).ok)
        self.assertTrue(sg.check_order_limit({"buys": 19, "buy_amount": 0}, 1, 10_000_000, CFG).ok)
        self.assertFalse(sg.check_order_limit({"buys": 1, "buy_amount": 4_900_000}, 200_000, 10_000_000, CFG).ok)
        self.assertTrue(sg.check_order_limit({"buys": 1, "buy_amount": 1_000_000}, 200_000, 10_000_000, CFG).ok)


class GuardedBuyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        null = logging.getLogger("test.safety_guard.null")
        null.addHandler(logging.NullHandler())
        null.propagate = False
        self.patches = [
            mock.patch.object(sg, "_STATE_FILE", Path(self.tmp.name) / "state.json"),
            mock.patch.object(sg, "_log", null),
            mock.patch.object(sg, "_emit", lambda *a, **k: None),
            mock.patch.object(sg, "get_safety_guard", return_value=dict(CFG)),
            mock.patch("telegram.tel_send.send_message"),
            mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={"market": "0"}),
            mock.patch.object(
                sg, "check_portfolio_risk", return_value=sg.SafetyCheck("portfolio_risk", "포트폴리오 리스크", True, "ok")
            ),
            mock.patch("api.ka10054.fetch_vi_events", return_value=[]),
            mock.patch(
                "api.ka10001.fn_ka10001",
                return_value={"return_code": 0, "cur_prc": "+10000", "flu_rt": "+1.00", "upl_pric": "+13000"},
            ),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _run(self, *, day_pnl: float, index_change: float) -> tuple[dict, mock.MagicMock]:
        portfolio = SimpleNamespace(total_assets=10_000_000, day_pnl=day_pnl)
        markets = {"0": _market("코스피", index_change), "10": _market("코스닥", 0.0)}
        with (
            mock.patch("trading.portfolio_manager.get_portfolio", return_value=portfolio),
            mock.patch("trading.market_analyzer.get_market_status", return_value=markets),
            mock.patch("api.kt10000.fn_kt10000", return_value={"return_code": 0, "ord_no": "1"}) as order,
        ):
            result = sg.guarded_buy("host", "005930", 10, 10_000, source="auto_buy", name="삼성전자")
        return result, order

    def test_blocked_order_never_reaches_api(self) -> None:
        result, order = self._run(day_pnl=-500_000, index_change=0.0)  # 당일 -5% ≥ 한도 3%
        order.assert_not_called()
        self.assertEqual(result["return_code"], sg.BLOCK_CODE)
        self.assertIn("당일 손실 한도", result["return_msg"])

    def test_index_crash_blocks(self) -> None:
        result, order = self._run(day_pnl=0, index_change=-2.4)
        order.assert_not_called()
        self.assertIn("지수 급락", result["return_msg"])

    def test_portfolio_risk_reject_blocks(self) -> None:
        reject = sg.SafetyCheck("portfolio_risk", "포트폴리오 리스크", False, "[Risk] 반도체 섹터 과노출로 매수 기각")
        with mock.patch.object(sg, "check_portfolio_risk", return_value=reject):
            result, order = self._run(day_pnl=0, index_change=0.0)
        order.assert_not_called()
        self.assertIn("반도체 섹터 과노출", result["return_msg"])

    def test_pass_sends_order_and_counts(self) -> None:
        result, order = self._run(day_pnl=0, index_change=0.0)
        order.assert_called_once()
        self.assertEqual(result["return_code"], 0)
        state = sg._load_state(datetime.now())
        self.assertEqual((state["buys"], state["buy_amount"]), (1, 100_000))


class WarmupTest(unittest.TestCase):
    """쿨다운 해제 → 워밍업 진입 → 익절 1회 시 조기 해제."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(sg, "_STATE_FILE", Path(self.tmp.name) / "state.json"),
            mock.patch.object(sg, "_emit", lambda *a, **k: None),
            mock.patch.object(sg, "get_safety_guard", return_value=dict(CFG)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_resume_starts_warmup_then_win_clears(self) -> None:
        last = NOW - timedelta(minutes=150)  # pause 120분 경과
        results = [{"loss": True, "code": f"A{i}", "at": (last - timedelta(minutes=i)).isoformat()} for i in (2, 1, 0)]
        check, resume = sg.check_loss_streak(results, "", NOW, CFG)
        self.assertTrue(check.ok)
        self.assertTrue(resume)

        remaining = sg.start_warmup(reason="연속 손절 3회 도달", now=NOW, cfg=CFG)
        self.assertEqual(remaining, 2)
        self.assertEqual(sg.get_warmup_scale(now=NOW), 0.5)
        st = sg.warmup_status(now=NOW)
        self.assertTrue(st["active"])
        self.assertEqual(st["remaining"], 2)
        self.assertIn("연속 손절", st["reason"])

        text = sg.format_warmup_status(now=NOW)
        self.assertIn("워밍업 모드: 활성", text)
        self.assertIn("잔여 2회", text)
        self.assertIn("진입 비중 50%", text)

        left = sg.note_warmup_buy(now=NOW)
        self.assertEqual(left, 1)
        self.assertEqual(sg.get_warmup_scale(now=NOW), 0.5)

        sg.record_trade_result("005930", loss=False, now=NOW)
        self.assertEqual(sg.get_warmup_scale(now=NOW), 1.0)
        self.assertFalse(sg.warmup_status(now=NOW)["active"])

    def test_warmup_exhausted_by_buys(self) -> None:
        sg.start_warmup(reason="연속 손절 쿨다운 해제", now=NOW, cfg=CFG)
        self.assertEqual(sg.note_warmup_buy(now=NOW), 1)
        self.assertEqual(sg.note_warmup_buy(now=NOW), 0)
        self.assertEqual(sg.get_warmup_scale(now=NOW), 1.0)

    def test_defaults_when_keys_missing(self) -> None:
        bare = {k: v for k, v in CFG.items() if k not in ("warmup_trades", "warmup_scale")}
        with mock.patch.object(sg, "get_safety_guard", return_value=bare):
            rem = sg.start_warmup(reason="테스트", now=NOW, cfg=bare)
            # cfg 인자로 bare 넘기면 warmup_trades 기본 2
            self.assertEqual(rem, 2)
            # get_warmup_scale 은 get_safety_guard() 를 쓰므로 bare 에서도 0.5 폴백
            self.assertEqual(sg.get_warmup_scale(now=NOW), 0.5)


if __name__ == "__main__":
    unittest.main()
