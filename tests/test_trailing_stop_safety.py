"""트레일링 스탑 본절 보호 · 매도 실패 복구 단위 테스트."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from trading import exit_policy, trailing_stop as trst


class EffectiveTrailFloorTest(unittest.TestCase):
    def test_enforce_raises_floor_to_breakeven(self) -> None:
        # 고점 10310 · dd 3.5% → trail≈9949 < BE(+0.3%)
        with mock.patch(
            "trading.exit_policy.breakeven", return_value=10030
        ), mock.patch(
            "utils.settings.get_trailing_stop_settings",
            return_value={"enforce_breakeven": True},
        ):
            floor = exit_policy.effective_trail_floor(10310, 10000, 0.0, 3.5, {"enforce_breakeven": True})
        self.assertEqual(floor, 10030.0)

    def test_enforce_false_uses_trail_only(self) -> None:
        floor = exit_policy.effective_trail_floor(
            10310, 10000, 0.0, 3.5, {"enforce_breakeven": False}
        )
        self.assertAlmostEqual(floor, 10310 * (1 - 0.035), places=4)

    def test_missing_settings_key_fallback(self) -> None:
        with mock.patch(
            "utils.settings.get_trailing_stop_settings",
            return_value={},  # enforce 키 누락 → 기본 True
        ), mock.patch("trading.exit_policy.breakeven", return_value=10030):
            floor = exit_policy.effective_trail_floor(10310, 10000, 0.0, 3.5, None)
        self.assertEqual(floor, 10030.0)


class TrailingStopBreakevenProtectTest(unittest.TestCase):
    def setUp(self) -> None:
        trst._armed = True
        trst.stop_event.clear()
        trst._sold.clear()
        trst._positions.clear()
        trst._codes_cache.clear()

    def tearDown(self) -> None:
        trst._armed = False
        trst._sold.clear()
        trst._positions.clear()
        trst._codes_cache.clear()

    def _arm_pos(self, *, avg: float = 10000.0, high: float = 10310.0) -> trst._Position:
        pos = trst._Position(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=10,
            avg_prc=avg,
            high_water=high,
            trailing_armed=True,
            atr_pct=0.0,
        )
        trst._positions["005930"] = pos
        trst._codes_cache = ["005930"]
        return pos

    def test_breakeven_triggers_before_loss(self) -> None:
        self._arm_pos()
        settings = {
            "drawdown_pct": 3.5,
            "min_profit_pct": 3.0,
            "enforce_breakeven": True,
            "sell_retry_backoff_sec": 10,
        }
        calls: list[tuple] = []

        def fake_execute(*args, **kwargs):
            calls.append(args)
            return True

        with mock.patch.object(trst, "get_trailing_stop_settings", return_value=settings), mock.patch(
            "trading.exit_policy.in_open_guard", return_value=False
        ), mock.patch("trading.exit_policy.confirm_sec", return_value=0.0), mock.patch(
            "trading.exit_policy.breakeven", return_value=10030
        ), mock.patch.object(trst, "_execute_sell", side_effect=fake_execute), mock.patch(
            "utils.stock_blacklist.is_blacklisted", return_value=False
        ):
            # confirm 시작
            trst._on_quote("005930", 10030)
            # confirm_sec=0 이라 즉시 재틱에 매도
            trst._on_quote("005930", 10030)

        self.assertEqual(len(calls), 1)
        # price=10030, reason=breakeven, 아직 손실(-0.4%) 전
        self.assertEqual(calls[0][3], 10030)
        self.assertEqual(calls[0][10], "breakeven")
        self.assertGreater(calls[0][3], 10000 * 0.996)  # -0.4% = 9960 보다 위

    def test_enforce_false_allows_deeper_drop(self) -> None:
        self._arm_pos(high=10310)
        settings = {
            "drawdown_pct": 3.5,
            "min_profit_pct": 3.0,
            "enforce_breakeven": False,
            "sell_retry_backoff_sec": 10,
        }
        # trail floor ≈ 9949 — 10030 에서는 아직 미발동
        with mock.patch.object(trst, "get_trailing_stop_settings", return_value=settings), mock.patch(
            "trading.exit_policy.in_open_guard", return_value=False
        ), mock.patch("trading.exit_policy.confirm_sec", return_value=0.0), mock.patch.object(
            trst, "_execute_sell", return_value=True
        ) as sell, mock.patch("utils.stock_blacklist.is_blacklisted", return_value=False):
            trst._on_quote("005930", 10030)
            trst._on_quote("005930", 10030)
            self.assertEqual(sell.call_count, 0)
            # trail 하한 이하
            trst._on_quote("005930", 9940)
            trst._on_quote("005930", 9940)
        self.assertEqual(sell.call_count, 1)
        self.assertEqual(sell.call_args[0][10], "trail")


class TrailingStopSellRetryTest(unittest.TestCase):
    def setUp(self) -> None:
        trst._armed = True
        trst.stop_event.clear()
        trst._sold.clear()
        trst._positions.clear()
        trst._codes_cache.clear()

    def tearDown(self) -> None:
        trst._armed = False
        trst._sold.clear()
        trst._positions.clear()
        trst._codes_cache.clear()

    def test_api_fail_keeps_position_and_backoff(self) -> None:
        pos = trst._Position(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=10,
            avg_prc=10000,
            high_water=10310,
            trailing_armed=True,
            in_flight=True,
        )
        trst._positions["005930"] = pos
        trst._codes_cache = ["005930"]

        with mock.patch("utils.session.get_host_url", return_value="https://x"), mock.patch(
            "trading.trade_log.register_order"
        ), mock.patch("utils.trade_strategy.strategy_scope"), mock.patch(
            "api.kt10001.fn_kt10001", return_value={"return_code": 1, "return_msg": "거부"}
        ), mock.patch.object(trst, "send_message"), mock.patch(
            "trading.auto_stop.remove_stop"
        ) as rem:
            ok = trst._execute_sell(
                "005930",
                "삼성전자",
                10,
                10030,
                0.3,
                10310,
                10000,
                2.7,
                3.5,
                10030,
                "breakeven",
                10.0,
            )
        self.assertFalse(ok)
        self.assertNotIn("005930", trst._sold)
        self.assertIn("005930", trst._positions)
        restored = trst._positions["005930"]
        self.assertFalse(restored.in_flight)
        self.assertEqual(restored.breach_at, 0.0)
        self.assertGreater(restored.retry_after, time.time())
        rem.assert_not_called()

    def test_exception_restores(self) -> None:
        pos = trst._Position(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=10,
            avg_prc=10000,
            high_water=10310,
            trailing_armed=True,
            in_flight=True,
        )
        trst._positions["005930"] = pos

        with mock.patch("utils.session.get_host_url", return_value="https://x"), mock.patch(
            "trading.trade_log.register_order", side_effect=RuntimeError("boom")
        ), mock.patch("utils.trade_strategy.strategy_scope"), mock.patch.object(
            trst, "send_message"
        ):
            ok = trst._execute_sell(
                "005930",
                "삼성전자",
                10,
                10030,
                0.3,
                10310,
                10000,
                2.7,
                3.5,
                10030,
                "breakeven",
                5.0,
            )
        self.assertFalse(ok)
        self.assertNotIn("005930", trst._sold)
        self.assertFalse(trst._positions["005930"].in_flight)

    def test_success_sold_and_remove_stop(self) -> None:
        pos = trst._Position(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=10,
            avg_prc=10000,
            high_water=10310,
            trailing_armed=True,
            in_flight=True,
        )
        trst._positions["005930"] = pos
        trst._codes_cache = ["005930"]

        with mock.patch("utils.session.get_host_url", return_value="https://x"), mock.patch(
            "trading.trade_log.register_order"
        ), mock.patch("utils.trade_strategy.strategy_scope"), mock.patch(
            "api.kt10001.fn_kt10001", return_value={"return_code": 0, "ord_no": "123"}
        ), mock.patch.object(trst, "send_message") as msg, mock.patch(
            "trading.auto_stop.remove_stop"
        ) as rem, mock.patch("trading.safety_guard.record_trade_result"), mock.patch(
            "utils.sell_cooldown.record_sell"
        ), mock.patch("utils.sell_cooldown.record_loss_sell"):
            ok = trst._execute_sell(
                "005930",
                "삼성전자",
                10,
                10030,
                0.3,
                10310,
                10000,
                2.7,
                3.5,
                10030,
                "breakeven",
                10.0,
            )
        self.assertTrue(ok)
        self.assertIn("005930", trst._sold)
        self.assertNotIn("005930", trst._positions)
        rem.assert_called_once_with("005930")
        text = msg.call_args[0][0]
        self.assertIn("[1] 트레일링 스탑 청산 및 보호 결과", text)
        self.assertIn("본절 하한 보호 발동", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")

    def test_retry_after_skips_quote(self) -> None:
        pos = trst._Position(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=10,
            avg_prc=10000,
            high_water=10310,
            trailing_armed=True,
            retry_after=time.time() + 60,
        )
        trst._positions["005930"] = pos
        settings = {
            "drawdown_pct": 3.5,
            "min_profit_pct": 3.0,
            "enforce_breakeven": True,
            "sell_retry_backoff_sec": 10,
        }
        with mock.patch.object(trst, "get_trailing_stop_settings", return_value=settings), mock.patch(
            "utils.stock_blacklist.is_blacklisted", return_value=False
        ), mock.patch.object(trst, "_execute_sell") as sell:
            trst._on_quote("005930", 10000)
        sell.assert_not_called()


if __name__ == "__main__":
    unittest.main()
