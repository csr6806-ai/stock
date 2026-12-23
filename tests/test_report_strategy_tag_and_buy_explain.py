"""보유현황 전략 태그와 매수금액·복합감액 쉬운 설명.

python -m unittest tests.test_report_strategy_tag_and_buy_explain
"""

from __future__ import annotations

import re
import unittest
from unittest import mock

from telegram.commands import report
from trading.auto_buy import (
    BuyCandidate,
    _cap_reason_to_ko,
    format_compound_soften_summary,
    format_size_story_lines,
    format_soften_detail_lines,
)

_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

_ROWS = [
    {
        "stk_nm": "삼성전자",
        "stk_cd": "A005930",
        "rmnd_qty": "10",
        "cur_prc": "61500",
        "avg_prc": "60000",
        "pl_amt": "15000",
        "pl_rt": "2.50",
        "evlt_amt": "615000",
    },
    {
        "stk_nm": "SK하이닉스",
        "stk_cd": "A000660",
        "rmnd_qty": "3",
        "cur_prc": "176000",
        "avg_prc": "180000",
        "pl_amt": "-12000",
        "pl_rt": "-2.22",
        "evlt_amt": "528000",
    },
    {
        "stk_nm": "에코프로",
        "stk_cd": "A086520",
        "rmnd_qty": "2",
        "cur_prc": "100000",
        "avg_prc": "100000",
        "pl_amt": "0",
        "pl_rt": "0.00",
        "evlt_amt": "200000",
    },
    {
        "stk_nm": "KODEX 레버리지",
        "stk_cd": "A122630",
        "rmnd_qty": "20",
        "cur_prc": "15300",
        "avg_prc": "15000",
        "pl_amt": "6000",
        "pl_rt": "2.00",
        "evlt_amt": "306000",
    },
]

_META = {
    "005930": {"strategy_key": "단타", "primary_cond_seq": "0", "matched_cond_seqs": ["0"]},
    "000660": {"strategy_key": "스윙", "primary_cond_seq": "1", "matched_cond_seqs": ["1"]},
    "086520": {"strategy_key": "역매공파", "primary_cond_seq": "", "matched_cond_seqs": []},
}


def _cand(**kwargs) -> BuyCandidate:
    base = dict(
        rank=1,
        code="005930",
        name="삼성전자",
        score=70,
        sd_score=60,
        avg_value=1000.0,
        stop=50000,
    )
    base.update(kwargs)
    return BuyCandidate(**base)


def _report_with_meta(meta):
    with (
        mock.patch.object(report, "_account_summary_lines", return_value=[]),
        mock.patch.object(report, "fetch_realized_pnl", return_value=None),
        mock.patch.object(report, "_format_unsettled_section", return_value=[]),
        mock.patch(
            "trading.condition_strategy.load_position_strategy_meta",
            return_value=meta,
        ) as loader,
    ):
        text = report.build_report_message({"acnt_evlt_dtl": _ROWS}, "host", deposit={})
    return text, loader


class HoldingsStrategyTagTest(unittest.TestCase):
    def test_strategy_badges_and_summary(self) -> None:
        text, loader = _report_with_meta(_META)
        self.assertEqual(loader.call_count, 1)
        self.assertIn("[전략: 단타 #0]", text)
        self.assertIn("[전략: 스윙 #1]", text)
        self.assertIn("[전략: 역매공파]", text)
        self.assertIn("[전략: 미지정]", text)
        total = 615000 + 528000 + 200000 + 306000
        self.assertIn(
            f"> 전략별 보유: 단타 1종목({615000 / total * 100:.1f}%) / "
            f"스윙 1종목({528000 / total * 100:.1f}%) / "
            f"역매공파 1종목({200000 / total * 100:.1f}%) / "
            f"미지정 1종목({306000 / total * 100:.1f}%)",
            text,
        )
        self.assertIsNone(_EMOJI.search(text))

    def test_meta_load_failure_falls_back_to_unassigned(self) -> None:
        with (
            mock.patch.object(report, "_account_summary_lines", return_value=[]),
            mock.patch.object(report, "fetch_realized_pnl", return_value=None),
            mock.patch.object(report, "_format_unsettled_section", return_value=[]),
            mock.patch(
                "trading.condition_strategy.load_position_strategy_meta",
                side_effect=RuntimeError("broken meta"),
            ),
        ):
            text = report.build_report_message({"acnt_evlt_dtl": _ROWS}, "host", deposit={})
        self.assertEqual(text.count("[전략: 미지정]"), 4)
        self.assertIn("> 전략별 보유: 미지정 4종목(100.0%)", text)
        self.assertIsNone(_EMOJI.search(text))

    def test_empty_meta_is_unassigned(self) -> None:
        text, loader = _report_with_meta({})
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(text.count("[전략: 미지정]"), 4)


class CapReasonKoreanTest(unittest.TestCase):
    def test_cap_reason_chain_and_prefixes(self) -> None:
        self.assertEqual(
            _cap_reason_to_ko("ROOM_20PCT>1R_CAP>COMBINED_SCALE"),
            "1종목 최대 비중(20%) 한도 -> 1회 손실 허용(1R) 한도 -> 복합 감액",
        )
        self.assertEqual(_cap_reason_to_ko("COND_CAP_단타"), "전략별 누적 상한")
        self.assertEqual(_cap_reason_to_ko("UNKNOWN_CAP"), "UNKNOWN_CAP")
        self.assertEqual(_cap_reason_to_ko(""), "")


class SizeStoryTest(unittest.TestCase):
    def test_arrow_flow_and_biggest_limit(self) -> None:
        c = _cand(qty=16, price=61500, order_price=61500)
        c.sizing_steps = [
            {"title": "기본 배정", "amount": 3000000},
            {"title": "1종목 비중(20%) 한도", "amount": 2000000},
            {"title": "복합 감액", "amount": 1000000},
        ]
        c.cap_reason = "ROOM_20PCT>COMBINED_SCALE"
        c.cond_max_amount_krw = 30_000_000
        c.cond_room_krw = 28_500_000
        text = "\n".join(format_size_story_lines(c))
        self.assertIn("기본 배정 3,000,000원 -> 1종목 비중(20%) 한도 2,000,000원 -> 복합 감액 1,000,000원", text)
        self.assertIn("가장 큰 제한: 1종목 비중(20%) 한도", text)
        self.assertIn("전략 상한 때문이 아님", text)
        self.assertIn("최종 주문", text)
        self.assertIsNone(_EMOJI.search(text))

    def test_skip_reason_when_qty_zero(self) -> None:
        c = _cand(qty=0)
        c.skip = "최소주문금액 미달"
        c.sizing_steps = [{"title": "기본 배정", "amount": 80000}]
        text = "\n".join(format_size_story_lines(c))
        self.assertIn("최소 주문 금액 미달로 제외", text)
        self.assertNotIn("주문하지 않음", text)

    def test_empty_steps_still_explains(self) -> None:
        c = _cand(qty=0, requested_alloc=500000)
        c.cap_reason = "MIN_ORDER"
        text = "\n".join(format_size_story_lines(c))
        self.assertIn("최소 주문 금액 미달", text)
        self.assertTrue(text.strip())


class SoftenDetailTest(unittest.TestCase):
    def test_min_formula_entry_soft_and_exclusions(self) -> None:
        c = _cand()
        c.scale_factors = {"GEMINI_BORDER": 0.75, "ENTRY_SOFT": 0.50, "SECTOR_CROWD": 0.50}
        c.soften_reasons = ["GEMINI_BORDER", "ENTRY_SOFT", "SECTOR_CROWD"]
        c.soften_details = ["PREFLIGHT_DRIFT", "GEMINI_CAUTION_HIGH:0.75"]
        cfg = {
            "tiered_soften_enabled": True,
            "orthogonal_soften_flags": ["GEMINI_BORDER"],
            "soften_count_exclude_tags": ["SECTOR_CROWD"],
            "min_combined_scale": 0.20,
            "max_soften_flags": 4,
        }
        text = "\n".join(format_soften_detail_lines(c, cfg))
        self.assertIn("세분화(0.75/0.50/0.25) 활성", text)
        self.assertIn("0.75배", text)
        self.assertIn("[직교 분리: 횟수 제외]", text)
        self.assertIn("여러 개 걸려도 1건으로 묶어 계산", text)
        self.assertIn("[횟수 제외]", text)
        self.assertIn("min(", text)
        self.assertIn("0.5배", text)
        self.assertIn("배율을 서로 곱하지 않고", text)
        self.assertIsNone(_EMOJI.search(text))

    def test_no_soften_is_full_allocation(self) -> None:
        c = _cand()
        text = "\n".join(format_soften_detail_lines(c, {"tiered_soften_enabled": True}))
        self.assertIn("복합감액: 해당 없음 (감액 없이 100% 배정)", text)

    def test_compound_summary_respects_disabled_tiered_flag(self) -> None:
        c = _cand()
        c.scale_factors = {"GEMINI_BORDER": 0.5}
        c.soften_reasons = ["GEMINI_BORDER"]
        report = format_compound_soften_summary([c], cfg={"tiered_soften_enabled": False})
        self.assertIn("비활성", report)
        self.assertNotIn("세분화 활성", report)
        self.assertIsNone(_EMOJI.search(report))


if __name__ == "__main__":
    unittest.main()
