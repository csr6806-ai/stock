"""손실 최소화 플레이북 정량 계산.  python -m unittest tests.test_loss_min_planner"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace

from trading.external_account import ExternalPortfolio, Holding, PositionEval
from trading.loss_min_planner import (
    NO_GAIN_REASON,
    build_loss_min_bundle,
    build_profit_loss_offset_plans,
    collect_rows,
    format_loss_min_report,
    format_playbook_fallback,
)
from trading.position_action import (
    HOLD,
    STAGNANT_EXIT,
    AccountAnalysis,
    ActionRules,
    MissedStopGuide,
    PositionAction,
    PositionAnalysis,
)

CFG = {
    "loss_min_enabled": True,
    "offset_fee_tax_pct": 0.23,
    "offset_min_gain_pct": 3.0,
    "offset_gain_sell_ratio": 0.5,
    "offset_max_pairs": 3,
    "step_trim_ratio": 0.3,
    "small_position_pct": 5.0,
    "small_loss_max_krw": 500000,
}
RULES = {
    "hard_stop_pct": -8.0,
    "collapse_max_score": 45,
    "exit_score": 60,
    "hold_score": 70,
    "rebound_exit_ratio": 0.5,
    "cross_sector_pct": 50,
}
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")


def _pf(positions: list[PositionEval], account: str = "삼증") -> ExternalPortfolio:
    return ExternalPortfolio(account, "삼성증권", positions)


def _pos(code: str, name: str, qty: int, avg: float, price: int) -> PositionEval:
    return PositionEval(Holding(code, name, qty, avg), price, 0.0)


class OffsetMathTest(unittest.TestCase):
    def test_fee_tax_offset_qty(self) -> None:
        rows = collect_rows(
            _pf(
                [
                    _pos("G", "수익주", 20, 10000, 11000),
                    _pos("L", "손실주", 30, 10000, 9000),
                ]
            )
        )
        plans, reason = build_profit_loss_offset_plans(rows, CFG, RULES)
        self.assertEqual(reason, "")
        self.assertEqual(len(plans), 1)
        plan = plans[0]
        fee = 0.0023
        gain_qty = 10
        net_gain = (11000 - 10000) * gain_qty - (11000 * gain_qty * fee)
        unit_loss = (10000 - 9000) + (9000 * fee)
        expect_qty = min(30, int(net_gain // unit_loss))
        self.assertEqual(plan["gain_sell_qty"], gain_qty)
        self.assertEqual(plan["loss_sell_qty"], expect_qty)
        self.assertGreater(plan["net_gain_krw"], 0)
        self.assertEqual(plan["remaining_loss_qty"], 30 - expect_qty)
        self.assertIn("상계", plan["note"])

    def test_qty_one_sells_all(self) -> None:
        rows = collect_rows(_pf([_pos("G", "수익주", 1, 10000, 12000), _pos("L", "손실주", 5, 10000, 9000)]))
        plans, _ = build_profit_loss_offset_plans(rows, CFG, RULES)
        self.assertEqual(plans[0]["gain_sell_qty"], 1)

    def test_zero_price_and_avg_are_skipped(self) -> None:
        pf = _pf(
            [
                PositionEval(Holding("Z", "제로", 10, 10000), 0, None, "시세 없음"),
                PositionEval(Holding("A", "평단제로", 10, 0), 10000, 0.0),
                _pos("L", "손실주", 4, 10000, 9000),
            ]
        )
        rows = collect_rows(pf)
        self.assertEqual([r["code"] for r in rows], ["L"])
        plans, reason = build_profit_loss_offset_plans(rows, CFG, RULES)
        self.assertEqual(plans, [])
        self.assertEqual(reason, NO_GAIN_REASON)

    def test_no_gain_reason(self) -> None:
        bundle = build_loss_min_bundle(
            _pf([_pos("L", "손실주", 10, 10000, 9000)]),
            cfg=CFG,
            rules=RULES,
        )
        self.assertEqual(bundle["offset_plans"], [])
        self.assertEqual(bundle["offset_unavailable_reason"], NO_GAIN_REASON)
        self.assertNotIn("OFFSET_PAIR", bundle["available_playbooks"])

    def test_near_offset_one_share(self) -> None:
        rows = collect_rows(
            _pf(
                [
                    _pos("G", "소폭수익", 10, 10000, 10400),
                    _pos("L", "깊은손실", 10, 10000, 8000),
                ]
            )
        )
        plans, _ = build_profit_loss_offset_plans(rows, CFG, RULES)
        self.assertEqual(len(plans), 1)
        self.assertTrue(plans[0]["near_offset"])
        self.assertEqual(plans[0]["loss_sell_qty"], 1)
        self.assertLess(plans[0]["net_combined_krw"], 0)

    def test_small_loss_trim(self) -> None:
        bundle = build_loss_min_bundle(
            _pf(
                [
                    _pos("BIG", "대형", 100, 10000, 10000),
                    _pos("S", "잡주", 2, 10000, 9000),
                ]
            ),
            cfg=CFG,
            rules=RULES,
        )
        names = [r["name"] for r in bundle["small_trims"]]
        self.assertIn("잡주", names)
        self.assertIn("SMALL_TRIM", bundle["available_playbooks"])


class PlaybookExposureTest(unittest.TestCase):
    def test_empty_playbooks_hidden(self) -> None:
        bundle = build_loss_min_bundle(
            _pf([_pos("F", "보합", 10, 10000, 10000)]),
            cfg=CFG,
            rules=RULES,
            cross_account_risk={"accounts": 1, "duplicates": [], "sector_weights": {}},
        )
        self.assertEqual(bundle["available_playbooks"], [])
        self.assertEqual(bundle["small_trims"], [])
        self.assertEqual(bundle["step_trims"], [])
        self.assertEqual(bundle["rebound_ladders"], [])
        self.assertEqual(bundle["time_stop_candidates"], [])
        self.assertEqual(bundle["cross_deoverlaps"], [])

    def test_six_playbooks_when_conditions_met(self) -> None:
        rules = ActionRules()
        pf = _pf(
            [
                _pos("G", "수익주", 20, 10000, 11200),
                _pos("D", "심층", 10, 10000, 8500),
                _pos("S", "잡주", 1, 5000, 4500),
                _pos("R", "반등", 8, 10000, 8000),
                _pos("T", "정체", 6, 10000, 9900),
            ]
        )
        analysis = AccountAnalysis(pf, rules)
        for p, kind, score, guide in (
            (pf.positions[0], HOLD, 80, None),
            (pf.positions[1], "full_stop", 40, None),
            (pf.positions[2], HOLD, 50, None),
            (
                pf.positions[3],
                "rebound_exit",
                65,
                MissedStopGuide("손절 놓침 구간", 9000, -10.0, -5.0, 7600, "방어", ("반등",)),
            ),
            (pf.positions[4], STAGNANT_EXIT, 55, None),
        ):
            action = PositionAction(kind, kind, "r")
            analysis.rows.append(PositionAnalysis(p, pf.weight_pct(p), action, SimpleNamespace(total=score), "", guide))
        bundle = build_loss_min_bundle(
            analysis,
            cfg=CFG,
            rules=RULES,
            cross_account_risk={
                "accounts": 2,
                "duplicates": [{"code": "D", "name": "심층", "accounts": ["삼증", "한투"], "qty": 20, "cost_share_pct": 12}],
                "sector_weights": {"반도체": 55},
                "thresholds": {"sector_pct": 50},
            },
        )
        for name in (
            "OFFSET_PAIR",
            "SMALL_TRIM",
            "LOSS_BUFFER_STEP",
            "REBOUND_LIMIT_LADDER",
            "TIME_STOP_SWAP",
            "CROSS_DUP_DEOVERLAP",
        ):
            self.assertIn(name, bundle["available_playbooks"], name)

    def test_fallback_and_report_have_no_emoji(self) -> None:
        bundle = build_loss_min_bundle(
            _pf([_pos("G", "수익주", 20, 10000, 11200), _pos("L", "손실주", 10, 10000, 9000)]),
            cfg=CFG,
            rules=RULES,
        )
        lines = format_playbook_fallback(bundle, "OFFSET_PAIR")
        report = format_loss_min_report("삼증", bundle, playbook="OFFSET_PAIR")
        blob = "\n".join(lines + report)
        self.assertIsNone(_EMOJI.search(blob))
        self.assertIn("OFFSET_PAIR", "\n".join(report))
        no_gain = build_loss_min_bundle(_pf([_pos("L", "손실주", 10, 10000, 9000)]), cfg=CFG, rules=RULES)
        text = "\n".join(format_loss_min_report("한투", no_gain))
        self.assertNotIn("OFFSET_PAIR", text)
        self.assertIn(NO_GAIN_REASON, text)


if __name__ == "__main__":
    unittest.main()
