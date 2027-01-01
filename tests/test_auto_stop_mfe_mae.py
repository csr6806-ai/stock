"""stage0 MFE/MAE · Pre-TP1 손절 상향 · qty sync · advance cfg · 포획률.

python -m unittest tests.test_auto_stop_mfe_mae
"""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest import mock

from trading import auto_stop as ast
from trading.auto_stop import StopEntry
from trading import exit_policy as ep
from trading.trade_review import (
    RoundTrip,
    TradeReview,
    format_mfe_mae_block,
    mfe_mae_stats,
    parse_mae_pct,
    parse_mfe_pct,
    parse_pre_tp1_armed,
)


CFG = {
    "confirm_sec": 60,
    "tp_confirm_sec": 0,
    "breakeven_pct": 0.3,
    "trail_k": [1.2, 1.0, 0.8],
    "trail_tiers_pct": [10.0, 20.0],
    "trail_min_pct": 2.0,
    "trail_max_pct": 6.0,
    "final_take_mode": "partial_trail",
    "pre_tp1_protect_enabled": True,
    "pre_tp1_trigger_ratio": 0.8,
    "pre_tp1_stop_scale": 0.5,
    "tp1_min_pct": 3.0,
}


def _entry(**kw) -> ast.StopEntry:
    e = ast.StopEntry(
        stk_cd="005930",
        stk_nm="삼성전자",
        qty=9,
        stop_price=95000,
        entry_price=100000,
        ord_no="1",
        registered_at="2026-01-01T00:00:00",
        status="held",
        tp1=103000,
        tp2=120000,
        stage=0,
        base_qty=9,
        atr_pct=3.0,
        initial_stop=95000,
    )
    for k, v in kw.items():
        setattr(e, k, v)
    return e


class CaptureRatioTest(unittest.TestCase):
    def test_normal(self) -> None:
        self.assertAlmostEqual(ast.capture_ratio(2.0, 4.0), 0.5)

    def test_zero_mfe_fallback(self) -> None:
        self.assertEqual(ast.capture_ratio(1.0, 0.0), 0.0)
        self.assertEqual(ast.capture_ratio(1.0, -1.0), 0.0)


class PreTp1ProtectHelperTest(unittest.TestCase):
    def test_triggers_at_80pct_and_scales_stop(self) -> None:
        # entry 100000 · stop 95000 · tp1 103000 → span 3000 · 80% = 2400 → hw 102400
        new = ep.pre_tp1_protect_stop(100000, 95000, 102400, 103000, CFG)
        self.assertIsNotNone(new)
        # 100000 - 5000*0.5 = 97500, KRX align down
        self.assertEqual(new, 97500)
        self.assertLess(new, 100000)

    def test_below_trigger_returns_none(self) -> None:
        self.assertIsNone(ep.pre_tp1_protect_stop(100000, 95000, 102000, 103000, CFG))

    def test_disabled(self) -> None:
        cfg = {**CFG, "pre_tp1_protect_enabled": False}
        self.assertIsNone(ep.pre_tp1_protect_stop(100000, 95000, 102400, 103000, cfg))


class Stage0MfeMaeTest(unittest.TestCase):
    def test_updates_high_and_low_before_tp1(self) -> None:
        e = _entry(high_water=0, low_water=0)
        out = ast.decide(e, 101000, 9, now=100.0, opening=False, cfg=CFG)
        self.assertIsNone(out)
        self.assertEqual(e.high_water, 101000)
        self.assertEqual(e.low_water, 101000)
        self.assertEqual(e.last_price, 101000)
        ast.decide(e, 99500, 9, now=101.0, opening=False, cfg=CFG)
        self.assertEqual(e.high_water, 101000)
        self.assertEqual(e.low_water, 99500)

    def test_pre_tp1_ratchets_stop_once(self) -> None:
        e = _entry(high_water=0, low_water=0, stop_price=95000, initial_stop=95000)
        # 102400 >= 80% of tp1 span
        ast.decide(e, 102400, 9, now=100.0, opening=False, cfg=CFG)
        self.assertTrue(e.pre_tp1_armed)
        self.assertEqual(e.stop_price, 97500)
        # further price below new stop does not lower it
        prev = e.stop_price
        ast.decide(e, 102500, 9, now=101.0, opening=False, cfg=CFG)
        self.assertGreaterEqual(e.stop_price, prev)


class AdvanceStageCfgTest(unittest.TestCase):
    def test_passes_cfg_to_breakeven(self) -> None:
        e = _entry(stage=0, high_water=100000, stop_price=95000)
        with mock.patch("trading.exit_policy.breakeven", return_value=100300) as be:
            ast._advance_stage(e, 103000, CFG)
        be.assert_called_once_with(100000, CFG)
        self.assertEqual(e.stage, 1)
        self.assertEqual(e.stop_price, 100300)


class SyncQtyDecreaseTest(unittest.TestCase):
    def test_syncs_partial_sell_qty(self) -> None:
        e = _entry(qty=9)
        entries = {e.stk_cd: e}
        holdings = {e.stk_cd: ast.Held(qty=5, price=100000, avg=100000, name="삼성전자")}
        with mock.patch("utils.stock_blacklist.is_blacklisted", return_value=False):
            changed = ast._sync("host", entries, holdings)
        self.assertTrue(changed)
        self.assertEqual(entries[e.stk_cd].qty, 5)


class ReviewParseTest(unittest.TestCase):
    def test_parse_reason_meta(self) -> None:
        reason = "손절가 이탈 (60초 확인) · 현재가 97,500원 · 손절가 97,500원 · MFE +2.40% · MAE -1.10% · HW 102,400 · LW 98,900 · PreTP1"
        self.assertAlmostEqual(parse_mfe_pct(reason), 2.4)
        self.assertAlmostEqual(parse_mae_pct(reason), -1.1)
        self.assertTrue(parse_pre_tp1_armed(reason))

    def test_format_block_and_stats(self) -> None:
        now = datetime(2026, 3, 2, 15, 0)
        trip = RoundTrip(
            "테스트",
            10,
            now,
            100000.0,
            now,
            97000,
            "auto_buy",
            "auto_stop",
            exit_reason="손절가 이탈 · MFE +2.40% · MAE -1.00% · PreTP1",
            mfe_pct=2.5,
            mae_pct=-1.0,
            pre_tp1_armed=True,
        )
        # exit_reason MFE도 2.50% 로 맞춤 (attach 시 덮어씀)
        trip.exit_reason = "손절가 이탈 · MFE +2.50% · MAE -1.00% · PreTP1"
        review = TradeReview(now.date(), now.date(), "paper", trips=[trip])
        stats = mfe_mae_stats(review.trips, cfg=CFG)
        self.assertIsNotNone(stats)
        self.assertEqual(stats.n, 1)
        self.assertEqual(stats.pre_tp1_armed, 1)
        self.assertEqual(stats.pre_tp1_giveback, 1)  # 2.5 >= 3*0.8 and loss
        text = "\n".join(format_mfe_mae_block(review))
        self.assertIn("장마감 청산 효율 및 MFE/MAE 복기", text)
        self.assertIn("수익 포획률", text)
        self.assertIn("Pre-TP1 방어 발동", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")

    def test_legacy_stop_entry_without_low_water(self) -> None:
        # asdict round-trip with missing keys via StopEntry filter
        raw = {
            "stk_cd": "005930",
            "stk_nm": "삼성전자",
            "qty": 1,
            "stop_price": 90000,
            "entry_price": 100000,
            "ord_no": "1",
            "registered_at": "2026-01-01T00:00:00",
            "high_water": 101000,
        }
        entry = ast.StopEntry(**{k: v for k, v in raw.items() if k in ast._FIELD_NAMES})
        self.assertEqual(entry.low_water, 0)
        self.assertFalse(entry.pre_tp1_armed)


class AutoStopSellQtyTest(unittest.TestCase):
    def test_full_exit_orders_tradeable_qty(self) -> None:
        from trading import sell_claim

        sell_claim.reset_sell_claims()
        entry = StopEntry("111111", "실패종목", 10, 1000, 1200, "1", "2026-12-30T15:00:00", status="held")
        placed: list[int] = []

        def _order(_host, _code, qty, fill_priority=True):
            placed.append(qty)
            return {"return_code": 0, "ord_no": "9"}

        with mock.patch("utils.sellable.resolve_order_qty", return_value=(4, "매매가능 4/10주")), mock.patch(
            "api.kt10001.fn_kt10001", side_effect=_order
        ), mock.patch("trading.trade_log.register_order"), mock.patch(
            "trading.safety_guard.record_trade_result"
        ), mock.patch("utils.sell_cooldown.record_sell"), mock.patch(
            "utils.sell_cooldown.record_loss_sell"
        ), mock.patch("trading.sell_followup.schedule_sell_followup"), mock.patch(
            "trading.fractional_manager.manager.register_sell"
        ), mock.patch.object(ast, "_notify"):
            ok = ast._sell("host", entry, 10, 1100, 10, "hold_expiry")
        sell_claim.reset_sell_claims()
        self.assertTrue(ok)
        self.assertEqual(placed, [4])

    def test_shortage_retries_with_refreshed_qty(self) -> None:
        from trading import sell_claim

        sell_claim.reset_sell_claims()
        entry = StopEntry("111111", "실패종목", 6, 1000, 1200, "1", "2026-12-30T15:00:00", status="held")
        calls = {"n": 0}
        placed: list[int] = []

        def _order(_host, _code, qty, fill_priority=True):
            calls["n"] += 1
            placed.append(qty)
            if calls["n"] == 1:
                return {
                    "return_code": 20,
                    "return_msg": "[2000](800033:모의투자 매도가능수량이 부족합니다.)",
                }
            return {"return_code": 0, "ord_no": "8"}

        with mock.patch(
            "utils.sellable.resolve_order_qty", side_effect=[(6, ""), (2, "매도미체결 1/1건 취소")]
        ), mock.patch("api.kt10001.fn_kt10001", side_effect=_order), mock.patch(
            "trading.trade_log.register_order"
        ), mock.patch("trading.safety_guard.record_trade_result"), mock.patch(
            "utils.sell_cooldown.record_sell"
        ), mock.patch("utils.sell_cooldown.record_loss_sell"), mock.patch(
            "trading.sell_followup.schedule_sell_followup"
        ), mock.patch("trading.fractional_manager.manager.register_sell"), mock.patch.object(
            ast, "_notify"
        ):
            ok = ast._sell("host", entry, 6, 1100, 6, "stop")
        sell_claim.reset_sell_claims()
        self.assertTrue(ok)
        self.assertEqual(placed, [6, 2])


class SettingsDefaultTest(unittest.TestCase):
    def test_exit_policy_pre_tp1_defaults(self) -> None:
        from utils.settings import get_exit_policy

        ep_cfg = get_exit_policy()
        self.assertTrue(ep_cfg["pre_tp1_protect_enabled"])
        self.assertAlmostEqual(float(ep_cfg["pre_tp1_trigger_ratio"]), 0.8)
        self.assertAlmostEqual(float(ep_cfg["pre_tp1_stop_scale"]), 0.5)


if __name__ == "__main__":
    unittest.main()
