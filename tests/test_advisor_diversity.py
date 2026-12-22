"""조언 반복 방지·관점 순환·원자적 이력 저장.  python -m unittest tests.test_advisor_diversity"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading import advisor_memory as mem
from trading import portfolio_advisor as pa
from trading.external_account import ExternalPortfolio, Holding, PositionEval
from trading.loss_min_planner import build_loss_min_bundle


CFG = {
    "enabled": True,
    "timeout_sec": 60,
    "total_timeout_sec": 150,
    "thinking_level": "low",
    "loss_min_enabled": True,
    "advice_history_size": 3,
    "repeat_similarity_threshold": 0.55,
    "advice_regen_on_repeat": True,
    "diversity_rotation_enabled": True,
    "offset_fee_tax_pct": 0.23,
    "offset_min_gain_pct": 3.0,
    "offset_gain_sell_ratio": 0.5,
    "offset_max_pairs": 3,
}


def _pf() -> ExternalPortfolio:
    return ExternalPortfolio(
        "삼증",
        "삼성증권",
        [
            PositionEval(Holding("G", "수익주", 20, 10000.0), 11200, 0.5),
            PositionEval(Holding("L", "손실주", 10, 10000.0), 9000, -0.5),
        ],
    )


class SimilarityAndRotationTest(unittest.TestCase):
    def test_identical_sentence_is_repeat(self) -> None:
        a = ["대응 조언: 카카오 비중을 줄이고 현금을 확보한다"]
        b = ["대응 조언: 카카오 비중을 줄이고 현금을 확보한다"]
        self.assertGreaterEqual(mem.calc_advice_similarity(a, b), 0.99)
        self.assertTrue(mem.is_repeat(a, b, {"repeat_similarity_threshold": 0.55}))
        other = ["상계: 수익주 10주 익절과 손실주 4주 매도로 합산 +1,200원"]
        self.assertLess(mem.calc_advice_similarity(a, other), 0.55)

    def test_select_next_playbook_rotates(self) -> None:
        avail = ["OFFSET_PAIR", "SMALL_TRIM", "LOSS_BUFFER_STEP"]
        history = [
            {"playbook": "OFFSET_PAIR"},
            {"playbook": "OFFSET_PAIR"},
        ]
        nxt = mem.select_next_playbook(avail, history)
        self.assertNotEqual(nxt, "OFFSET_PAIR")
        self.assertIn(nxt, avail)
        only = mem.select_next_playbook(["SMALL_TRIM"], [{"playbook": "SMALL_TRIM"}])
        self.assertEqual(only, "SMALL_TRIM")

    def test_large_move_prefers_matching_playbook(self) -> None:
        nxt = mem.select_next_playbook(
            ["OFFSET_PAIR", "REBOUND_LIMIT_LADDER", "LOSS_BUFFER_STEP"],
            [{"playbook": "OFFSET_PAIR"}],
            delta={"movers": [{"code": "R", "delta_pct": -2.4}]},
            code_playbooks={"R": "REBOUND_LIMIT_LADDER"},
        )
        self.assertEqual(nxt, "REBOUND_LIMIT_LADDER")


class DeltaAndStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "external_advice_history.json"
        self._orig = mem.history_path()
        mem.set_history_path(self.path)

    def tearDown(self) -> None:
        mem.set_history_path(self._orig)
        self.tmp.cleanup()

    def test_delta_unchanged_and_moved(self) -> None:
        mem.record_advice(
            "삼증",
            {
                "playbook": "OFFSET_PAIR",
                "total_return_pct": -10.0,
                "total_pnl_krw": -100000,
                "position_returns": {"A": -5.0, "B": 2.0},
                "position_names": {"A": "에이", "B": "비"},
                "bullets": ["이전"],
            },
            cfg=CFG,
        )
        flat = mem.build_delta_from_last_advice(
            "삼증",
            {"total_return_pct": -10.1, "total_pnl_krw": -101000, "position_returns": {"A": -5.2, "B": 2.1}},
        )
        self.assertTrue(flat["unchanged"])
        moved = mem.build_delta_from_last_advice(
            "삼증",
            {
                "total_return_pct": -8.0,
                "total_pnl_krw": -80000,
                "position_returns": {"A": -2.0, "B": 2.0},
                "position_names": {"A": "에이"},
            },
        )
        self.assertFalse(moved["unchanged"])
        self.assertEqual(moved["movers"][0]["code"], "A")
        self.assertAlmostEqual(moved["total_return_pct_delta"], 2.0)

    def test_atomic_save_and_history_cap(self) -> None:
        for i in range(5):
            mem.record_advice("한투", {"playbook": "SMALL_TRIM", "bullets": [f"줄{i}"], "total_return_pct": i}, cfg=CFG)
        rows = mem.load_account_history("한투")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["bullets"], ["줄2"])
        self.assertTrue(self.path.is_file())
        self.assertFalse(self.path.with_name(self.path.name + ".tmp").exists())
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["한투"]), 3)


class RepeatGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "external_advice_history.json"
        self._orig = mem.history_path()
        mem.set_history_path(self.path)

    def tearDown(self) -> None:
        mem.set_history_path(self._orig)
        self.tmp.cleanup()

    def test_regen_once_then_fallback(self) -> None:
        repeated = "대응 조언: 과다 비중을 줄이고 반등 시 분할 탈출하며 손실 종목을 정리한다"
        mem.record_advice("삼증", {"bullets": [repeated], "playbook": "OFFSET_PAIR", "total_return_pct": -1}, cfg=CFG)
        calls = {"n": 0}

        async def fake_post(body, **kw):
            calls["n"] += 1
            text = json.dumps({"bullets": [repeated, repeated + " 추가", repeated + " 재확인", repeated]})
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}, None

        with (
            mock.patch.object(pa, "post_gemini_async", fake_post),
            mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={}),
            mock.patch("utils.settings.get_portfolio_advisor", return_value=CFG),
            mock.patch("trading.watch_real_depth.enrich_diagnosis_payload", side_effect=lambda data, pf, host=None: data),
        ):
            result = pa.diagnose_portfolio(_pf())
        self.assertGreaterEqual(calls["n"], 2)
        self.assertTrue(result.bullets)
        self.assertNotEqual(result.bullets[0], repeated)
        joined = " ".join(result.bullets)
        self.assertTrue("상계" in joined or "소액" in joined or "주" in joined)

    def test_regen_success_keeps_new_wording(self) -> None:
        repeated = "대응 조언: 과다 비중을 줄이고 반등 시 분할 탈출하며 손실 종목을 정리한다"
        fresh = "대응 조언: 수익주 10주 부분 익절 세후 수치로 손실주 4주를 상계 매도한다"
        mem.record_advice("삼증", {"bullets": [repeated], "playbook": "SMALL_TRIM"}, cfg=CFG)
        calls = {"n": 0}

        async def fake_post(body, **kw):
            calls["n"] += 1
            bullet = repeated if calls["n"] == 1 else fresh
            text = json.dumps({"bullets": [bullet, bullet, bullet, bullet]})
            return {"candidates": [{"content": {"parts": [{"text": text}]}}]}, None

        with (
            mock.patch.object(pa, "post_gemini_async", fake_post),
            mock.patch("utils.stock_lookup.lookup_stock_meta", return_value={}),
            mock.patch("utils.settings.get_portfolio_advisor", return_value=CFG),
            mock.patch("trading.watch_real_depth.enrich_diagnosis_payload", side_effect=lambda data, pf, host=None: data),
        ):
            result = pa.diagnose_portfolio(_pf())
        self.assertEqual(calls["n"], 2)
        self.assertIn("상계 매도", result.bullets[0])
        self.assertTrue(result.loss_min_lines)


class BundleSmokeTest(unittest.TestCase):
    def test_bundle_builds_for_guard_portfolio(self) -> None:
        bundle = build_loss_min_bundle(_pf(), cfg=CFG)
        self.assertTrue(bundle["enabled"])
        self.assertTrue(bundle["offset_plans"])


if __name__ == "__main__":
    unittest.main()
