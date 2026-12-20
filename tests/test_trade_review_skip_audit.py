"""매수 스킵 기회비용 복기 단위 테스트."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from trading.trade_review import format_buy_skip_review_block, summarize_buy_skip_outcomes

_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_CFG = {
    "skip_audit_path": "",
    "skip_eval_horizons_days": [1, 3, 5],
    "skip_miss_threshold_pct": 2.0,
    "skip_avoid_threshold_pct": -1.5,
    "skip_min_samples_for_verdict": 5,
}


def _write(path: Path, rows: list[dict | str]) -> None:
    lines = []
    for row in rows:
        lines.append(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class SkipAuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "buy_skip_audit.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_skip_audit_deduplicates_same_day_code_reason(self) -> None:
        _write(
            self.path,
            [
                {
                    "date": "2026-12-19 10:00:00",
                    "code": "005930",
                    "ref_price": 100.0,
                    "reason_code": "SECTOR_MAX_COUNT",
                },
                {
                    "date": "2026-12-19 14:00:00",
                    "code": "005930",
                    "ref_price": 110.0,
                    "reason_code": "SECTOR_MAX_COUNT",
                },
            ],
        )

        def lookup(code: str, day: str, horizon: int) -> float | None:
            return 100.0

        stats = summarize_buy_skip_outcomes(
            "20261219", "20261219", audit_path=str(self.path), price_lookup=lookup, cfg=_CFG
        )
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0].n, 1)
        self.assertAlmostEqual(stats[0].avg_ret_1d or 0.0, 0.0)

    def test_skip_audit_computes_forward_returns_1_3_5d(self) -> None:
        _write(
            self.path,
            [
                {"date": "20261218", "code": "005930", "ref_price": 100.0, "reason_code": "A"},
                {"date": "20261218", "code": "000660", "ref_price": 200.0, "reason_code": "A"},
            ],
        )
        prices = {
            ("005930", 1): 101.0,
            ("005930", 3): 103.0,
            ("005930", 5): None,
            ("000660", 1): 204.0,
            ("000660", 3): 210.0,
            ("000660", 5): 220.0,
        }

        def lookup(code: str, day: str, horizon: int) -> float | None:
            return prices[(code, horizon)]

        stats = summarize_buy_skip_outcomes(
            "20261218", "20261218", audit_path=str(self.path), price_lookup=lookup, cfg=_CFG
        )
        self.assertEqual(stats[0].n, 2)
        self.assertAlmostEqual(stats[0].avg_ret_1d or 0.0, 1.5)
        self.assertAlmostEqual(stats[0].avg_ret_3d or 0.0, 4.0)
        self.assertAlmostEqual(stats[0].avg_ret_5d or 0.0, 10.0)
        self.assertEqual(stats[0].evaluated, 2)

    def test_skip_audit_verdict_overfilter_vs_defense(self) -> None:
        rows = []
        for i in range(5):
            rows.append(
                {
                    "date": "20261219",
                    "code": f"10000{i}",
                    "ref_price": 100.0,
                    "reason_code": "COMPOUND_SOFTEN_LIMIT",
                }
            )
            rows.append(
                {
                    "date": "20261219",
                    "code": f"20000{i}",
                    "ref_price": 100.0,
                    "reason_code": "SECTOR_MAX_COUNT",
                }
            )
        _write(self.path, rows)

        def lookup(code: str, day: str, horizon: int) -> float | None:
            if code.startswith("1"):
                return 104.0
            return 97.0

        stats = {
            item.reason_code: item
            for item in summarize_buy_skip_outcomes(
                "20261219", "20261219", audit_path=str(self.path), price_lookup=lookup, cfg=_CFG
            )
        }
        self.assertEqual(stats["COMPOUND_SOFTEN_LIMIT"].verdict, "과잉차단의심")
        self.assertEqual(stats["SECTOR_MAX_COUNT"].verdict, "방어우수")

    def test_skip_audit_low_sample_verdict(self) -> None:
        _write(
            self.path,
            [
                {"date": "20261219", "code": "005930", "ref_price": 100.0, "reason_code": "MIN_COMBINED_SCALE"},
            ],
        )
        stats = summarize_buy_skip_outcomes(
            "20261219",
            "20261219",
            audit_path=str(self.path),
            price_lookup=lambda code, day, horizon: 100.4,
            cfg=_CFG,
        )
        self.assertEqual(stats[0].verdict, "표본부족")

    def test_skip_audit_missing_file_and_bad_lines_safe(self) -> None:
        missing = Path(self._tmp.name) / "nope.jsonl"
        self.assertEqual(
            summarize_buy_skip_outcomes("20261219", "20261219", audit_path=str(missing), cfg=_CFG),
            [],
        )
        _write(
            self.path,
            [
                "{not json",
                {"date": "20261219", "code": "005930", "ref_price": 0, "reason_code": "X"},
                {"date": "20261219", "code": "000660", "ref_price": 100.0, "reason_code": "X"},
            ],
        )
        stats = summarize_buy_skip_outcomes(
            "20261219",
            "20261219",
            audit_path=str(self.path),
            price_lookup=lambda code, day, horizon: 101.0,
            cfg=_CFG,
        )
        self.assertEqual(stats[0].n, 1)

    def test_skip_audit_report_emoji_free(self) -> None:
        _write(
            self.path,
            [{"date": "20261219", "code": "005930", "ref_price": 100.0, "reason_code": "X"}],
        )
        stats = summarize_buy_skip_outcomes(
            "20261219",
            "20261219",
            audit_path=str(self.path),
            price_lookup=lambda code, day, horizon: 99.0,
            cfg=_CFG,
        )
        text = "\n".join(format_buy_skip_review_block(stats, start="20261219", end="20261219"))
        self.assertIn("====================", text)
        self.assertIn("[9]", text)
        self.assertIn("*", text)
        self.assertIn("-", text)
        self.assertIn(">", text)
        self.assertIsNone(_EMOJI.search(text))


if __name__ == "__main__":
    unittest.main()
