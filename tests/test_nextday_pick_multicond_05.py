"""장전·장후 추천 검색식 0~5 전수 조회·공정 선별·연속성.
python -m unittest tests.test_nextday_pick_multicond_05
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from api.condition_catalog import condition_labels, parse_cond_seq_list
from telegram.commands import pick_cmd
from trading.kiwoom_tr_manager import FlowData
from trading.morning_pick import MorningItem, _attach_continuity_tags, morning_blocks, run_morning
from trading.nextday_pick import (
    PickResult,
    _compute_rank_score,
    _multi_cond_bonus,
    _scan_condition_hits,
    _select_fair_candidates,
    pick_blocks,
    run_pick,
)
from trading.smart_score import SmartScore

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")
_CFG = {
    "use_composite_rank_key": True,
    "leader_bonus_per_pt": 1.0,
    "leader_bonus_cap": 8.0,
    "min_avg_value_krw": 0,
    "stock_event_warn_penalty": 0,
    "pick_history_log_enabled": False,
    "max_scan_stocks": 60,
    "per_seq_min_quota": 4,
    "multi_cond_bonus_per_extra": 2.0,
    "multi_cond_bonus_cap": 6.0,
    "morning_history_log_enabled": False,
    "morning_continuity_tag_enabled": True,
}


def _score(total: int) -> SmartScore:
    return SmartScore(total=total, conclusion=f"{total}점", sections=[], factors=[])


def _flow(code: str, name: str = "") -> FlowData:
    data = FlowData(stk_cd=code, stk_nm=name or code)
    data.investor = [SimpleNamespace()]
    data.prices = [("20261222", 10000), ("20261221", 9900)]
    return data


class ParseAndLabelTest(unittest.TestCase):
    def test_parse_six_seqs_and_labels(self) -> None:
        seqs = parse_cond_seq_list("0,1,2,3,4,5")
        self.assertEqual(seqs, ["0", "1", "2", "3", "4", "5"])
        with mock.patch("utils.condition_names.condition_name", side_effect=lambda s: f"이름{s}"):
            text = condition_labels(seqs)
        self.assertIn("0(이름0)", text)
        self.assertIn("5(이름5)", text)
        self.assertIn(" + ", text)


class ScanIsolationTest(unittest.TestCase):
    def test_one_fail_one_empty_keeps_others(self) -> None:
        def fake_stocks(seq):
            if seq == "5":
                raise TimeoutError("타임아웃")
            if seq == "4":
                return []
            return [(f"00000{seq}", f"종목{seq}")]

        with mock.patch("trading.nextday_pick.fetch_condition_stocks", side_effect=fake_stocks):
            hits, raw_n, unique_n, _tags, _prim, seqs, stats = _scan_condition_hits("0,1,2,3,4,5")
        self.assertEqual(seqs, ["0", "1", "2", "3", "4", "5"])
        by_seq = {row["seq"]: row for row in stats}
        self.assertEqual(by_seq["4"]["status"], "EMPTY")
        self.assertEqual(by_seq["5"]["status"], "FAIL")
        self.assertEqual(sum(1 for row in stats if row["status"] == "OK"), 4)
        self.assertEqual(unique_n, 4)
        self.assertEqual(raw_n, 4)
        self.assertEqual(len(hits), 4)


class FairSelectTest(unittest.TestCase):
    def test_quota_keeps_late_seqs(self) -> None:
        hits = []
        # 앞 식에 종목이 많아도 3·4·5번이 상한에서 빠지지 않아야 한다.
        for seq, n in (("0", 20), ("1", 18), ("2", 16), ("3", 10), ("4", 9), ("5", 8)):
            for i in range(n):
                hits.append((f"{seq}{i:03d}", f"s{seq}{i}", [seq]))
        hits.append(("MULTI", "다중", ["0", "3", "5"]))
        selected, dropped = _select_fair_candidates(
            hits, seqs=["0", "1", "2", "3", "4", "5"], max_scan=60, quota=4
        )
        self.assertEqual(len(selected), 60)
        self.assertGreater(dropped, 0)
        codes = {row[0] for row in selected}
        self.assertIn("MULTI", codes)
        for seq in ("3", "4", "5"):
            owned = [row for row in selected if seq in row[2]]
            self.assertGreaterEqual(len(owned), 4, seq)


class MultiBonusTest(unittest.TestCase):
    def test_bonus_affects_rank_not_total_or_ok_gate(self) -> None:
        score = _score(58)
        base = _compute_rank_score(score, _CFG, hit_count=1)
        boosted = _compute_rank_score(score, _CFG, hit_count=3)
        self.assertEqual(base, 58.0)
        self.assertEqual(_multi_cond_bonus(3, _CFG), 4.0)
        self.assertEqual(boosted, 62.0)
        self.assertEqual(score.total, 58)
        self.assertLess(score.total, 60)


class RunPickMetaTest(unittest.TestCase):
    def test_run_pick_records_stats_and_uses_max_scan(self) -> None:
        def fake_stocks(seq):
            if seq == "5":
                raise RuntimeError("미등록")
            if seq == "4":
                return []
            return [(f"10{seq}000", f"N{seq}")]

        def fake_flow(host, code, name=""):
            return _flow(code, name)

        with (
            mock.patch("trading.nextday_pick.fetch_condition_stocks", side_effect=fake_stocks),
            mock.patch("trading.nextday_pick.fetch_flow_data", side_effect=fake_flow),
            mock.patch("trading.nextday_pick.calculate_smart_score", side_effect=lambda data: _score(70)),
            mock.patch("trading.nextday_pick._portfolio_snapshot", return_value=(set(), {}, {}, None)),
            mock.patch("trading.nextday_pick._swap_lines_for_pick", return_value=[]),
            mock.patch("trading.nextday_pick._nextday_cfg", return_value=dict(_CFG)),
            mock.patch(
                "trading.nextday_pick._pick_filter_cfg",
                return_value={
                    "exclude_held_in_pick": False,
                    "respect_sector_cap": False,
                    "event_calendar_enabled": False,
                    "bear_regime_top_n_cap": 2,
                    "bear_regime_score_bonus": 10,
                    "event_high_impact_top_n_cap": 2,
                },
            ),
            mock.patch("trading.market_analyzer.get_market_status", return_value={}),
            mock.patch("trading.nextday_pick._append_pick_history_jsonl"),
        ):
            result = run_pick("host", "0,1,2,3,4,5", top_n=2)
        self.assertEqual(result.unique_n, 4)
        self.assertEqual(result.analyzed_n, 4)
        self.assertTrue(any(row["status"] == "FAIL" for row in result.seq_stats))
        self.assertIn("0", result.cond_name + "".join(result.seqs))
        blocks = pick_blocks(result, top_n=2)
        text = "\n".join(blocks)
        self.assertIn("검색식별 포착 현황", text)
        self.assertIn("FAIL", text)
        self.assertIsNone(_EMOJI.search(text))


class PickCmdTest(unittest.TestCase):
    def test_execute_pick_passes_top_n(self) -> None:
        captured = {}

        def fake_run(host, cond_seq, **kwargs):
            captured.update(kwargs)
            captured["cond_seq"] = cond_seq
            return PickResult(cond_seq, "이름", found=0)

        with (
            mock.patch.object(pick_cmd, "_login_host", return_value="host"),
            mock.patch.object(pick_cmd, "run_pick", side_effect=fake_run),
            mock.patch.object(pick_cmd, "pick_blocks", return_value=["ok"]),
            mock.patch.object(pick_cmd, "send_html_blocks"),
            mock.patch.object(pick_cmd, "send_message"),
        ):
            ok, msg = pick_cmd.execute_pick("0,2", 3)
        self.assertTrue(ok)
        self.assertIn("익일 추천", msg)
        self.assertEqual(captured.get("top_n"), 3)
        self.assertEqual(captured.get("cond_seq"), "0,2")

    def test_execute_pick_reports_missing_login(self) -> None:
        with mock.patch.object(pick_cmd, "_login_host", return_value=""), mock.patch.object(pick_cmd, "send_message"):
            ok, msg = pick_cmd.execute_pick("0", 3)
        self.assertFalse(ok)
        self.assertIn("로그인", msg)

    def test_execute_morning_falls_back_to_cond_seq(self) -> None:
        captured = {}

        def fake_morning(host, cond_seq, top_n, **kwargs):
            captured["cond_seq"] = cond_seq
            return SimpleNamespace()

        with (
            mock.patch.object(pick_cmd, "_login_host", return_value="host"),
            mock.patch.object(pick_cmd, "get_nextday_pick", return_value={"cond_seq": "0,1,2,3,4,5", "morning_cond_seq": "", "top_n": 3}),
            mock.patch.object(pick_cmd, "run_morning", side_effect=fake_morning),
            mock.patch.object(pick_cmd, "morning_blocks", return_value=["ok"]),
            mock.patch.object(pick_cmd, "send_html_blocks"),
            mock.patch.object(pick_cmd, "send_message"),
        ):
            ok, msg = pick_cmd.execute_morning()
        self.assertTrue(ok)
        self.assertIn("오전 추천", msg)
        self.assertEqual(captured["cond_seq"], "0,1,2,3,4,5")


class ContinuityTest(unittest.TestCase):
    def test_tags_and_morning_report_no_emoji(self) -> None:
        items = [
            MorningItem(_flow("005930", "삼성"), _score(72)),
            MorningItem(_flow("000660", "하이닉스"), _score(66)),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pick_history.jsonl"
            row = {
                "run_at": (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds"),
                "mode": "nextday",
                "picks": [{"code": "005930", "name": "삼성"}],
            }
            path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
            _attach_continuity_tags(items, enabled=True, path=path)
        self.assertEqual(items[0].continuity_tag, "전일연속")
        self.assertEqual(items[1].continuity_tag, "신규포착")

        from trading.morning_pick import MorningResult

        morning = MorningResult(
            cond_seq="0,1,2,3,4,5",
            cond_name="0+1",
            found=2,
            items=items,
            top_n=2,
            seqs=["0", "1", "2", "3", "4", "5"],
            seq_stats=[
                {"seq": "0", "name": "단타", "status": "OK", "count": 2, "error": ""},
                {"seq": "4", "name": "눌림", "status": "EMPTY", "count": 0, "error": ""},
                {"seq": "5", "name": "신고가", "status": "FAIL", "count": 0, "error": "타임아웃"},
            ],
            unique_n=2,
            analyzed_n=2,
        )
        items[0].hit_seqs = ["0", "2"]
        with mock.patch("trading.morning_pick.format_gap_filter_report", return_value="갭 요약"):
            with mock.patch("trading.nextday_pick.score_breakdown_lines", return_value=["* 구성: 테스트"]):
                with mock.patch("trading.nextday_pick.support_watch", return_value=""):
                    text = "\n".join(morning_blocks(morning))
        self.assertIn("전일연속", text)
        self.assertIn("검색식별 포착 현황", text)
        self.assertIsNone(_EMOJI.search(text))


class MorningRunContinuityTest(unittest.TestCase):
    def test_run_morning_does_not_change_scores(self) -> None:
        pick = PickResult(
            cond_seq="0,1",
            cond_name="라벨",
            found=1,
            ranked=[(_flow("005930", "삼성"), _score(72))],
            seqs=["0", "1"],
            hit_seqs={"005930": ["0", "1"]},
        )
        with (
            mock.patch("trading.morning_pick.run_pick", return_value=pick),
            mock.patch("trading.morning_pick.classify_by_gap", return_value=SimpleNamespace(deferred=[], immediate=[])),
            mock.patch("trading.morning_pick._swap_lines_for_morning", return_value=[]),
            mock.patch("trading.morning_pick._append_morning_history"),
            mock.patch("trading.morning_pick._recent_nextday_codes", return_value={"005930"}),
            mock.patch(
                "trading.morning_pick._morning_cfg",
                return_value={"morning_continuity_tag_enabled": True, "morning_history_log_enabled": False},
            ),
        ):
            result = run_morning("host", "0,1", 3)
        self.assertEqual(result.items[0].score.total, 72)
        self.assertEqual(result.items[0].continuity_tag, "전일연속")


if __name__ == "__main__":
    unittest.main()
