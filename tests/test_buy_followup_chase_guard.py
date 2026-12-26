"""미체결 추격 매수 max_chase_pct · 스프레드 가드 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading import buy_followup as bf
from trading.buy_followup import BuyFollowupJob, ChaseGuardResult


_GUARDS = {
    "max_chase_pct": 1.2,
    "max_spread_ticks": 3,
    "allow_market_fallback": True,
    "max_followup_steps": 10,
    "followup_rest_on_max_chase": False,
    "followup_max_age_sec": 300,
}


def _job(**kw) -> BuyFollowupJob:
    base = dict(
        host="h",
        stk_cd="005930",
        stk_nm="삼성전자",
        ord_no="0001234",
        ord_qty=10,
        ord_uv=70000,
        qty_before=0,
        oso_keys_before=frozenset(),
        strategy="telegram",
    )
    base.update(kw)
    return BuyFollowupJob(**base)


class SettingsGuardsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_buy_followup_guards, get_buy_time_settings

        with mock.patch(
            "utils.settings.load_settings",
            return_value={"buy_time": {"timeout_sec": 30, "mode": "market"}},
        ):
            g = get_buy_followup_guards()
            sec, mode = get_buy_time_settings()
        self.assertEqual(sec, 30)
        self.assertEqual(mode, "market")
        self.assertEqual(g["max_chase_pct"], 1.2)
        self.assertEqual(g["max_spread_ticks"], 3)
        self.assertTrue(g["allow_market_fallback"])
        self.assertEqual(g["max_followup_steps"], 10)


class ChaseCapTest(unittest.TestCase):
    def test_max_chase_price(self) -> None:
        self.assertAlmostEqual(bf._max_chase_price(10000, 1.2), 10120.0)
        self.assertIsNone(bf._max_chase_price(10000, 0))
        self.assertIsNone(bf._max_chase_price(0, 1.2))

    def test_guard_blocks_over_chase(self) -> None:
        job = _job(ord_uv=10000)
        with mock.patch.object(bf, "_current_price", return_value=10200):
            r = bf._check_chase_and_spread_guard("h", job, 10000.0, 10100, _GUARDS, cur=10200)
        self.assertFalse(r.ok)
        self.assertIn("추격 상한 초과", r.reason)
        self.assertGreater(r.drift_pct or 0, 1.2)

    def test_guard_blocks_wide_spread(self) -> None:
        job = _job(ord_uv=10000)
        with mock.patch.object(bf, "_current_price", return_value=10050), mock.patch.object(
            bf, "_live_spread_ticks", return_value=10
        ):
            r = bf._check_chase_and_spread_guard("h", job, 10000.0, 10050, _GUARDS, cur=10050)
        self.assertFalse(r.ok)
        self.assertIn("호가 스프레드 과대", r.reason)
        self.assertEqual(r.spread_ticks, 10)

    def test_allow_market_false(self) -> None:
        job = _job()
        cfg = {**_GUARDS, "allow_market_fallback": False}
        with mock.patch.object(bf, "_current_price", return_value=70050):
            r = bf._check_chase_and_spread_guard("h", job, 70000.0, 70050, cfg, cur=70050)
        self.assertFalse(r.ok)
        self.assertFalse(r.allow_market)

    def test_quote_fail_blocks_blind_market(self) -> None:
        job = _job()
        r = bf._check_chase_and_spread_guard("h", job, 70000.0, 70100, _GUARDS, cur=0)
        self.assertFalse(r.ok)
        self.assertIn("현재가 조회 실패", r.reason)

    def test_spread_fail_open_when_book_missing(self) -> None:
        job = _job(ord_uv=10000)
        with mock.patch.object(bf, "_current_price", return_value=10050), mock.patch.object(
            bf, "_live_spread_ticks", return_value=None
        ):
            r = bf._check_chase_and_spread_guard("h", job, 10000.0, 10050, _GUARDS, cur=10050)
        self.assertTrue(r.ok)
        self.assertFalse(r.allow_market)


class RunJobChaseAbortTest(unittest.TestCase):
    def test_abort_when_cur_over_chase(self) -> None:
        job = _job(ord_uv=10000, ord_qty=5)
        with mock.patch(
            "trading.buy_followup.get_buy_time_settings", return_value=(1, "market")
        ), mock.patch(
            "trading.buy_followup.get_buy_followup_guards", return_value=_GUARDS
        ), mock.patch(
            "trading.buy_followup.time.sleep"
        ), mock.patch(
            "trading.buy_followup._is_still_pending",
            return_value=(True, 5, {"ord_pric": "10000", "stex_tp": "1"}),
        ), mock.patch(
            "utils.order_session.current_session",
            return_value=SimpleNamespace(continuous=True),
        ), mock.patch.object(
            bf, "_current_price", return_value=10200
        ), mock.patch.object(
            bf, "_cancel", return_value=True
        ) as cancel, mock.patch.object(
            bf, "_place_market"
        ) as mkt, mock.patch.object(
            bf, "_place_limit"
        ) as lim, mock.patch.object(
            bf, "_notify"
        ) as notify, mock.patch.object(
            bf, "_followup_regime", return_value=None
        ):
            bf._run_job(job)
        cancel.assert_called()
        mkt.assert_not_called()
        lim.assert_not_called()
        text = "\n".join(str(c.args[0]) for c in notify.call_args_list)
        self.assertIn("미체결 추격 매수 중단", text)
        self.assertIn("추격 상한 초과", text)
        self.assertNotIn("🚀", text)


class ReportFormatTest(unittest.TestCase):
    def test_abort_report_format(self) -> None:
        text = bf.format_chase_abort_report(
            stk_nm="삼성전자",
            stk_cd="005930",
            anchor_price=70000,
            cur=71000,
            drift_pct=1.43,
            reason="추격 상한 초과(+1.43% > +1.20%)",
            remain=3,
            max_chase_pct=1.2,
            max_spread_ticks=3,
        )
        self.assertIn("[1] 미체결 추격 매수 중단", text)
        self.assertIn("최초 주문가: 70,000원", text)
        self.assertIn("====================", text)
        self.assertIn("슬리피지 방어", text)


if __name__ == "__main__":
    unittest.main()
