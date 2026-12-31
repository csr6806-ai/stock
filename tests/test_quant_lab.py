"""퀀트 랩 — 시간순 분할·지표·과최적화 거절·승인·롤백."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock
from pathlib import Path
from zoneinfo import ZoneInfo

from trading import quant_lab as ql

_KST = ZoneInfo("Asia/Seoul")


def _row(i: int, ret: float, *, kr: float, us: float, mode: str = "pick") -> dict:
    ts = datetime(2026, 10, 1, 9, 30, tzinfo=_KST) + timedelta(days=i // 4, minutes=i)
    return {
        "ts": ts.isoformat(timespec="seconds"),
        "group": ts.strftime("%Y-%m-%d"),
        "code": f"{i:06d}",
        "return_pct": ret,
        "signal_tag": "EVENT_TAILWIND_BUY" if ret > 0 else "NONE",
        "sector_code": "IT",
        "market_regime": "SIDEWAYS",
        "pick_mode": mode,
        "skipped": False,
        "gap_excess_pct": None,
        "us_return_pct": 1.2 if us > 60 else -0.4,
        "kr_rank_score": kr,
        "us_score": us,
        "lag": False,
        "tailwind": us > 60,
        "skip_return_pct": None,
    }


class QuantLabTest(unittest.TestCase):
    def test_iso_pick_time_keeps_hour(self) -> None:
        stamp = ql._parse_ts("2026-12-30T21:00:00")
        self.assertIsNotNone(stamp)
        self.assertEqual(stamp.hour, 21)
        self.assertEqual(stamp.minute, 0)
        aware = ql._parse_ts("2026-12-30T21:00:00+09:00")
        self.assertEqual(aware.hour, 21)

    def test_nextday_pick_matches_next_session_fill(self) -> None:
        realized = {("005930", "2027-01-04"): 1.7}
        self.assertIsNone(ql.match_realized_return(realized, "005930", "2026-12-30", pick_mode="morning"))
        self.assertEqual(
            ql.match_realized_return(realized, "005930", "2026-12-30", pick_mode="pick"),
            1.7,
        )
        self.assertEqual(ql.next_session_day("2026-12-30"), "2027-01-04")
        both = {("005930", "2026-12-30"): -3.5, ("005930", "2027-01-04"): 2.1}
        self.assertEqual(
            ql.match_realized_return(both, "005930", "2026-12-30", pick_mode="pick"),
            2.1,
        )
        self.assertEqual(
            ql.match_realized_return(both, "005930", "2026-12-30", pick_mode="morning"),
            -3.5,
        )

    def test_nextday_fill_is_not_counted_twice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist = root / "logs" / "nextday_pick"
            hist.mkdir(parents=True)
            (hist / "pick_history.jsonl").write_text(
                json.dumps({
                    "run_at": "2026-12-30T21:00:00",
                    "picks": [{"code": "005930", "rank_score": 70}],
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            realized = {("005930", "2027-01-04"): 1.7}
            with mock.patch.object(ql, "_trade_returns", return_value=realized):
                rows = ql.ingest_records(root, lookback_days=400)
            closed = [row for row in rows if row.get("return_pct") is not None]
            self.assertEqual(len(closed), 1)
            self.assertEqual(closed[0]["return_pct"], 1.7)
            self.assertTrue(str(closed[0]["ts"]).startswith("2026-12-30"))

    def test_unmatched_fill_is_not_a_pick_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            realized = {("005930", "2026-12-30"): 1.7}
            with mock.patch.object(ql, "_trade_returns", return_value=realized):
                rows = ql.ingest_records(root, lookback_days=400)
            self.assertEqual(rows, [])

    def test_same_day_trips_keep_earlier_return(self) -> None:
        class _Trip:
            def __init__(self, code: str, day: str, pnl: float) -> None:
                self.code = code
                self.entry_time = datetime.strptime(day, "%Y-%m-%d")
                self.pnl_pct = pnl

        review = type("Review", (), {"trips": [_Trip("005930", "2026-12-30", 10.0), _Trip("005930", "2026-12-30", -10.0)]})()
        with mock.patch("trading.trade_review.review_trades", return_value=review):
            realized = ql._trade_returns(Path("."))
        self.assertIn(("005930", "2026-12-30"), realized)
        self.assertAlmostEqual(realized[("005930", "2026-12-30")], -1.0)
        self.assertNotEqual(realized[("005930", "2026-12-30")], -10.0)

    def test_shared_fill_is_counted_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist = root / "logs" / "nextday_pick"
            hist.mkdir(parents=True)
            (hist / "pick_history.jsonl").write_text(
                json.dumps({
                    "run_at": "2026-12-29T21:00:00",
                    "picks": [{"code": "005930", "rank_score": 70}],
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (hist / "morning_history.jsonl").write_text(
                json.dumps({
                    "ts": "2026-12-30T09:30:00",
                    "items": [{"code": "005930", "total": 70}],
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            realized = {("005930", "2026-12-30"): 1.7}
            with mock.patch.object(ql, "_trade_returns", return_value=realized):
                rows = ql.ingest_records(root, lookback_days=400)
            closed = [row for row in rows if row.get("code") == "005930" and row.get("return_pct") is not None]
            self.assertEqual(len(closed), 1)
            self.assertEqual(closed[0]["return_pct"], 1.7)
            self.assertEqual(closed[0]["pick_mode"], "pick")
            self.assertTrue(str(closed[0]["ts"]).startswith("2026-12-29"))

    def test_metrics_math(self) -> None:
        metrics = ql.compute_metrics([2.0, 2.0, -1.0, -1.0])
        self.assertEqual(metrics["sample_count"], 4)
        self.assertEqual(metrics["win_rate_pct"], 50.0)
        self.assertEqual(metrics["avg_win_pct"], 2.0)
        self.assertEqual(metrics["avg_loss_pct"], -1.0)
        self.assertEqual(metrics["profit_factor"], 2.0)
        self.assertEqual(metrics["avg_rr"], 2.0)
        self.assertEqual(metrics["ev_pct"], 0.5)

    def test_chronological_split_has_no_shuffle(self) -> None:
        rows = [_row(i, 1.0, kr=50, us=50) for i in range(10)]
        shuffled = list(reversed(rows))
        train, oos = ql.chronological_split(shuffled, 0.70)
        self.assertEqual(len(train), 7)
        self.assertEqual(len(oos), 3)
        self.assertLessEqual(train[-1]["ts"], oos[0]["ts"])
        self.assertEqual([r["ts"] for r in train + oos], [r["ts"] for r in sorted(rows, key=lambda r: r["ts"])])

    def test_rejects_small_sample_degradation_and_mdd(self) -> None:
        cfg = ql.lab_settings()
        baseline = {
            "us_sector_weight_morning": 0.55,
            "us_sector_weight_pick": 0.50,
            "max_gap_excess_pct": 3.0,
            "lag_bonus_pts": 0.0,
            "tailwind_bonus_high": 0.0,
        }
        small = [_row(i, 1.0, kr=40, us=80) for i in range(8)]
        out = ql.evaluate_candidate(small, dict(baseline, us_sector_weight_pick=0.60), baseline, cfg)
        self.assertTrue(any("sample_count" in r for r in out["reject_reasons"]))

        # 앞쪽은 수익, 뒤쪽 OOS 는 손실이 커 기준 대비 개선이 없고 MDD 도 커진다.
        rows = []
        for i in range(24):
            if i < 16:
                rows.append(_row(i, 1.5, kr=80, us=40))
            else:
                rows.append(_row(i, -3.0, kr=30, us=90))
        bad = ql.evaluate_candidate(rows, dict(baseline, us_sector_weight_pick=0.65), baseline, cfg)
        self.assertFalse(bad["passed"])
        self.assertTrue(bad["reject_reasons"])

        mdd_cfg = dict(cfg, max_mdd_ratio=1.0, min_sample_size=4)
        mixed = [_row(i, 2.0 if i % 2 == 0 else -0.2, kr=50, us=50) for i in range(12)]
        # 동일 표본이면 OOS 개선이 없어 거절되고, MDD 비율 한도도 평가된다.
        same = ql.evaluate_candidate(mixed, dict(baseline), baseline, mdd_cfg)
        self.assertIn("oos ev not above baseline", same["reject_reasons"])

    def test_promote_backs_up_and_updates_only_target_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "config" / "data"
            data.mkdir(parents=True)
            settings = {
                "take_profit_rate": 3.0,
                "nextday_pick": {"us_sector_weight_pick": 0.50, "top_n": 3},
                "us_open_bias": {"max_gap_excess_pct": 3.0},
            }
            (data / "settings.json").write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
            (data / "settings-default.json").write_text("{}", encoding="utf-8")
            (data / "quant_lab_candidates.json").write_text(
                json.dumps({
                    "candidates": [{
                        "candidate_id": "ql_20261231_01",
                        "status": "SHADOW",
                        "params": {"us_sector_weight_pick": 0.60},
                        "params_changed": {"us_sector_weight_pick": 0.60},
                    }]
                }),
                encoding="utf-8",
            )
            ok, msg = ql.promote_candidate("ql_20261231_01", root)
            self.assertTrue(ok, msg)
            saved = json.loads((data / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["nextday_pick"]["us_sector_weight_pick"], 0.60)
            self.assertTrue(saved["nextday_pick"]["us_sector_weight_use_mode"])
            self.assertEqual(saved["nextday_pick"]["top_n"], 3)
            self.assertEqual(saved["take_profit_rate"], 3.0)
            backups = list((data / "backups").glob("settings_*.json"))
            self.assertEqual(len(backups), 1)
            restored = json.loads(backups[0].read_text(encoding="utf-8"))
            self.assertEqual(restored["nextday_pick"]["us_sector_weight_pick"], 0.50)

    def test_promote_drops_candidate_from_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "config" / "data"
            data.mkdir(parents=True)
            (data / "settings.json").write_text(
                json.dumps({"nextday_pick": {"us_sector_weight_pick": 0.50}}),
                encoding="utf-8",
            )
            (data / "settings-default.json").write_text("{}", encoding="utf-8")
            cand = {
                "candidate_id": "ql_20261231_03",
                "status": "SHADOW",
                "params": {"us_sector_weight_pick": 0.60},
                "params_changed": {"us_sector_weight_pick": 0.60},
                "candidate_oos_ev": 1.2,
            }
            (data / "quant_lab_candidates.json").write_text(
                json.dumps({"candidates": [cand]}),
                encoding="utf-8",
            )
            (data / "quant_lab_report.json").write_text(
                json.dumps({
                    "as_of": "2026-12-31T21:00:00",
                    "sample_count": 20,
                    "candidates": [cand],
                    "segments": {"signal_tag": []},
                }),
                encoding="utf-8",
            )
            before = ql.snapshot_payload(root)
            self.assertEqual([row.get("candidate_id") for row in before.get("shadow") or []], ["ql_20261231_03"])
            ok, msg = ql.promote_candidate("ql_20261231_03", root)
            self.assertTrue(ok, msg)
            after = ql.snapshot_payload(root)
            self.assertEqual(after.get("shadow"), [])

    def test_promote_clears_opening_sector_context(self) -> None:
        from trading import us_open_bias

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "config" / "data"
            data.mkdir(parents=True)
            (data / "settings.json").write_text(
                json.dumps({"nextday_pick": {"us_sector_weight_pick": 0.50}}),
                encoding="utf-8",
            )
            (data / "settings-default.json").write_text("{}", encoding="utf-8")
            (data / "quant_lab_candidates.json").write_text(
                json.dumps({
                    "candidates": [{
                        "candidate_id": "ql_20261231_02",
                        "status": "SHADOW",
                        "params": {"us_sector_weight_pick": 0.60},
                        "params_changed": {"us_sector_weight_pick": 0.60},
                    }]
                }),
                encoding="utf-8",
            )
            us_open_bias._CTX = object()
            us_open_bias._CTX_HOST = "host"
            us_open_bias._CTX_AT = 1.0
            ok, msg = ql.promote_candidate("ql_20261231_02", root)
            self.assertTrue(ok, msg)
            self.assertIsNone(us_open_bias._CTX)
            self.assertEqual(us_open_bias._CTX_HOST, "")

    def test_rollback_restores_settings_verbatim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "config" / "data"
            data.mkdir(parents=True)
            original = '{\n  "nextday_pick": {"us_sector_weight_pick": 0.5},\n  "keep": true\n}\n'
            (data / "settings.json").write_text(original, encoding="utf-8")
            (data / "settings-default.json").write_text("{}", encoding="utf-8")
            (data / "quant_lab_candidates.json").write_text(
                json.dumps({
                    "candidates": [{
                        "candidate_id": "ql_1",
                        "status": "SHADOW",
                        "params_changed": {"us_sector_weight_pick": 0.6},
                        "params": {"us_sector_weight_pick": 0.6},
                    }]
                }),
                encoding="utf-8",
            )
            ok, _msg = ql.promote_candidate("ql_1", root)
            self.assertTrue(ok)
            ok, _msg = ql.rollback_last_promotion(root)
            self.assertTrue(ok)
            self.assertEqual((data / "settings.json").read_text(encoding="utf-8"), original)
            saved = json.loads((data / "quant_lab_candidates.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["candidates"][0]["status"], "SHADOW")
            ok, msg = ql.promote_candidate("ql_1", root)
            self.assertTrue(ok, msg)

    def test_recm_ret5_is_not_a_closed_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "logs" / "recm" / "recm_log.csv"
            path.parent.mkdir(parents=True)
            path.write_text(
                "run_date,code,ret5,mode,total,strategy,regime,run_id\n"
                "2026-12-30,005930,4.2,pick,80,EVENT,BULL,r1\n",
                encoding="utf-8",
            )
            rows = ql.ingest_records(root, lookback_days=400)
            closed = [row for row in rows if row.get("code") == "005930" and row.get("return_pct") is not None]
            self.assertEqual(closed, [])

    def test_missing_and_corrupt_jsonl_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "logs" / "nextday_pick" / "pick_history.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text("{bad\n\n{\"run_at\": \"2026-12-30T21:00:00\", \"picks\": []}\n", encoding="utf-8")
            rows = list(ql.iter_jsonl(path))
            self.assertEqual(len(rows), 1)
            ingested = ql.ingest_records(root, lookback_days=400)
            self.assertIsInstance(ingested, list)

    def test_report_has_no_emoji_and_run_does_not_touch_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "config" / "data"
            data.mkdir(parents=True)
            settings = {"nextday_pick": {"us_sector_weight_pick": 0.5}}
            text = json.dumps(settings)
            (data / "settings.json").write_text(text, encoding="utf-8")
            (data / "settings-default.json").write_text(
                json.dumps({"quant_lab": {"min_sample_size": 15, "train_ratio": 0.7}}),
                encoding="utf-8",
            )
            records = [_row(i, 1.0 if i % 2 == 0 else -0.5, kr=60, us=55) for i in range(20)]
            report = ql.run_lab(root, records=records, notify=False)
            self.assertTrue(report["ok"])
            self.assertFalse(ql._has_emoji(report["report_text"]))
            self.assertIn("[1] 클로즈드루프 퀀트 랩 검증 요약", report["report_text"])
            self.assertTrue(
                "자동 반영 OFF" in report["report_text"] or "승인 대기 후보 없음" in report["report_text"]
            )
            self.assertEqual((data / "settings.json").read_text(encoding="utf-8"), text)

    def test_weight_candidate_can_pass_when_oos_improves(self) -> None:
        cfg = dict(ql._DEFAULTS)
        baseline = {
            "us_sector_weight_morning": 0.55,
            "us_sector_weight_pick": 0.50,
            "max_gap_excess_pct": 3.0,
            "lag_bonus_pts": 0.0,
            "tailwind_bonus_high": 0.0,
        }
        rows = []
        for day in range(10):
            # 국내 점수가 높은 종목은 손실, 미국 점수가 높은 종목은 수익.
            rows.append(_row(day * 4 + 0, -2.0, kr=100, us=20))
            rows.append(_row(day * 4 + 1, -1.5, kr=98, us=22))
            rows.append(_row(day * 4 + 2, 2.0, kr=40, us=70))
            rows.append(_row(day * 4 + 3, 1.8, kr=38, us=68))
        out = ql.evaluate_candidate(rows, dict(baseline, us_sector_weight_pick=0.65), baseline, cfg)
        self.assertGreaterEqual(out["sample_count"], 15)
        self.assertTrue(out["passed"], out["reject_reasons"])
        self.assertGreater(out["candidate_oos_ev"], out["baseline_oos_ev"])
        self.assertIsNotNone(out["candidate_oos_mdd_pct"])
        self.assertNotEqual(out["candidate_oos_mdd_pct"], out["mdd_ratio"])

    def test_snapshot_shows_candidate_mdd_percent_apart_from_ratio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "config" / "data"
            data.mkdir(parents=True)
            (data / "quant_lab_report.json").write_text(
                json.dumps({
                    "as_of": "2026-12-31T09:00:00",
                    "sample_count": 20,
                    "baseline_oos": {"ev_pct": 0.4, "win_rate_pct": 55, "avg_rr": 1.2, "mdd_contrib_pct": 4.5},
                    "candidates": [{
                        "candidate_id": "ql_20261231_01",
                        "status": "SHADOW",
                        "candidate_oos_ev": 0.8,
                        "mdd_ratio": 1.1,
                        "candidate_oos_mdd_pct": 4.95,
                        "oos_win_rate_pct": 60,
                        "oos_avg_rr": 1.4,
                    }],
                    "segments": {"signal_tag": []},
                }),
                encoding="utf-8",
            )
            snap = ql.snapshot_payload(root)
            self.assertEqual(snap["baseline_metrics"]["mdd_contrib_pct"], 4.5)
            self.assertEqual(snap["shadow"][0]["candidate_oos_mdd_pct"], 4.95)
            self.assertEqual(snap["shadow"][0]["mdd_ratio"], 1.1)


if __name__ == "__main__":
    unittest.main()
