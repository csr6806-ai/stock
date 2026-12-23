"""sector_analyzer 락 해제 · host 캐시 분리 · overrides 캐시 · close 결측 방어."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from trading import sector_analyzer as sa


def _flow_body(name: str = "전기전자", code: str = "013") -> dict:
    return {
        "return_code": 0,
        "inds_netprps": [
            {
                "inds_nm": name,
                "inds_cd": code,
                "flu_rt": "150",
                "frgnr_netprps": "10",
                "orgn_netprps": "5",
            }
        ],
    }


def _index_rows() -> list[dict]:
    rows = []
    for i in range(25):
        rows.append({"dt": f"202612{i+1:02d}", "cur_prc": str(1000 + i), "trde_prica": "10000"})
    return rows


class SectorAnalyzerCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self.analyzer = sa.SectorAnalyzer(cache_min=15)

    def test_cached_other_key_not_blocked_by_slow_fetch(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def slow_flow(host, mrkt_tp):
            if mrkt_tp == "0":
                started.set()
                release.wait(timeout=2)
            return _flow_body("전기전자" if mrkt_tp == "0" else "반도체", "013" if mrkt_tp == "0" else "014")

        with mock.patch.object(sa, "fn_ka10051", side_effect=slow_flow), mock.patch.object(
            sa, "fetch_index_daily", return_value=_index_rows()
        ):
            # 코스닥 캐시를 먼저 채운다
            self.analyzer.status("https://host", "10", "반도체")
            worker = threading.Thread(
                target=lambda: self.analyzer.status("https://host", "0", "전기전자")
            )
            worker.start()
            self.assertTrue(started.wait(timeout=1))
            t0 = time.monotonic()
            hit = self.analyzer.status("https://host", "10", "반도체")
            elapsed = time.monotonic() - t0
            release.set()
            worker.join(timeout=2)
        self.assertIsNotNone(hit)
        self.assertLess(elapsed, 0.05)

    def test_same_key_singleflight(self) -> None:
        calls = {"n": 0}
        gate = threading.Event()

        def flow(host, mrkt_tp):
            calls["n"] += 1
            gate.wait(timeout=2)
            return _flow_body()

        with mock.patch.object(sa, "fn_ka10051", side_effect=flow), mock.patch.object(
            sa, "fetch_index_daily", return_value=_index_rows()
        ):
            threads = [
                threading.Thread(target=lambda: self.analyzer.status("https://host", "0", "전기전자"))
                for _ in range(5)
            ]
            for th in threads:
                th.start()
            time.sleep(0.05)
            gate.set()
            for th in threads:
                th.join(timeout=2)
        self.assertEqual(calls["n"], 1)

    def test_host_separates_cache(self) -> None:
        calls: list[str] = []

        def flow(host, mrkt_tp):
            calls.append(host)
            return _flow_body()

        with mock.patch.object(sa, "fn_ka10051", side_effect=flow), mock.patch.object(
            sa, "fetch_index_daily", return_value=_index_rows()
        ):
            self.analyzer.status("https://real", "0", "전기전자")
            self.analyzer.status("https://mock", "0", "전기전자")
            self.analyzer.status("https://real", "0", "전기전자")
        self.assertEqual(calls, ["https://real", "https://mock"])
        self.assertIn(("https://real", "0"), self.analyzer._flows)
        self.assertIn(("https://mock", "0"), self.analyzer._flows)

    def test_cache_cap_evicts_oldest(self) -> None:
        now = time.monotonic()
        for i in range(sa._MAX_CACHE_ENTRIES + 5):
            self.analyzer._flows[(f"h{i}", "0")] = (now + i, {"x": {}})
        self.analyzer._evict_if_needed(self.analyzer._flows)
        self.assertLessEqual(len(self.analyzer._flows), sa._MAX_CACHE_ENTRIES)
        self.assertNotIn(("h0", "0"), self.analyzer._flows)


class OverrideCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        sa._overrides_cache = None
        sa._overrides_warned = False

    def tearDown(self) -> None:
        sa._overrides_cache = None

    def test_same_mtime_reads_once_and_reload_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sector_map.json"
            path.write_text(json.dumps({"overrides": {"005930": "전기전자"}}), encoding="utf-8")
            reads = {"n": 0}
            real_read = Path.read_text

            def counted(self, *args, **kwargs):
                if self == path:
                    reads["n"] += 1
                return real_read(self, *args, **kwargs)

            with mock.patch.object(sa, "_MAP_FILE", path), mock.patch.object(Path, "read_text", counted):
                first = sa._load_overrides()
                second = sa._load_overrides()
                self.assertEqual(first["005930"], "전기전자")
                self.assertEqual(second["005930"], "전기전자")
                self.assertEqual(reads["n"], 1)
                time.sleep(0.02)
                path.write_text(json.dumps({"overrides": {"005930": "반도체"}}), encoding="utf-8")
                third = sa._load_overrides()
            self.assertEqual(third["005930"], "반도체")
            self.assertEqual(reads["n"], 2)

    def test_missing_and_corrupt_return_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            with mock.patch.object(sa, "_MAP_FILE", missing):
                self.assertEqual(sa._load_overrides(), {})
            bad = Path(tmp) / "bad.json"
            bad.write_text("{", encoding="utf-8")
            sa._overrides_cache = None
            with mock.patch.object(sa, "_MAP_FILE", bad):
                self.assertEqual(sa._load_overrides(), {})


class MetricsGuardTest(unittest.TestCase):
    def test_missing_close_and_bad_values(self) -> None:
        self.assertIsNone(sa.stock_sector_metrics(None))
        self.assertIsNone(sa.stock_sector_metrics(pd.DataFrame()))
        self.assertIsNone(sa.stock_sector_metrics(pd.DataFrame({"open": [1, 2, 3, 4, 5, 6]})))
        zero = pd.DataFrame({"close": [1, 1, 1, 1, 1, 0]})
        self.assertIsNone(sa.stock_sector_metrics(zero))
        nan = pd.DataFrame({"close": [1, 1, 1, 1, 1, float("nan")]})
        self.assertIsNone(sa.stock_sector_metrics(nan))
        ok = pd.DataFrame(
            {
                "close": [100, 101, 102, 103, 104, 105],
                "high": [101, 102, 103, 104, 105, 106],
                "low": [99, 100, 101, 102, 103, 104],
                "open": [100, 101, 102, 103, 104, 105],
                "trade_value": [1000] * 6,
            }
        )
        metrics = sa.stock_sector_metrics(ok)
        self.assertIsNotNone(metrics)
        self.assertGreater(metrics.change_pct, 0)

    def test_for_stock_none_meta(self) -> None:
        analyzer = sa.SectorAnalyzer()
        with mock.patch.object(sa, "lookup_stock_meta", return_value=None):
            self.assertIsNone(analyzer.for_stock("https://host", "005930"))


if __name__ == "__main__":
    unittest.main()
