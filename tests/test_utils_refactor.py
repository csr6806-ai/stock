"""공통 유틸 통합 — utils.formatters (숫자·수량·종목코드) · utils.file_io (Thread-safe 원자적 JSON).
python -m unittest tests.test_utils_refactor"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from utils import file_io
from utils.formatters import abs_int, normalize_stk_cd, parse_qty, to_float


class ToFloatTest(unittest.TestCase):
    def test_kiwoom_signed_strings(self) -> None:
        self.assertEqual(to_float("+61,300"), 61300.0)
        self.assertEqual(to_float("-000000012345"), -12345.0)
        self.assertEqual(to_float("--19"), -19.0)  # 키움 하락 부호 중복
        self.assertEqual(to_float(" 1.5 "), 1.5)
        self.assertEqual(to_float(12), 12.0)
        self.assertEqual(to_float(-3.25), -3.25)

    def test_default_for_empty_or_invalid(self) -> None:
        for raw in (None, "", "  ", "-", "abc", "1,2a", float("nan"), float("inf"), True):
            self.assertEqual(to_float(raw), 0.0, raw)
            self.assertIsNone(to_float(raw, None), raw)

    def test_absolute(self) -> None:
        self.assertEqual(to_float("-61,300", absolute=True), 61300.0)
        self.assertEqual(to_float("--19", absolute=True), 19.0)
        self.assertEqual(to_float(-2.5, absolute=True), 2.5)
        self.assertIsNone(to_float("", None, absolute=True))


class AbsIntTest(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(abs_int("-61,300"), 61300)
        self.assertEqual(abs_int("+1234.9"), 1234)
        self.assertEqual(abs_int(None), 0)
        self.assertEqual(abs_int(""), 0)
        self.assertEqual(abs_int("abc"), 0)
        self.assertEqual(abs_int("nan"), 0)


class ParseQtyTest(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(parse_qty("1,234"), 1234)
        self.assertEqual(parse_qty(" 000010 "), 10)
        self.assertEqual(parse_qty(7), 7)

    def test_default(self) -> None:
        self.assertEqual(parse_qty("1.5"), 0)
        self.assertEqual(parse_qty("abc"), 0)
        self.assertIsNone(parse_qty(None, None))
        self.assertIsNone(parse_qty("", None))


class NormalizeStkCdTest(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(normalize_stk_cd("A005930"), "005930")
        self.assertEqual(normalize_stk_cd(" 5930 "), "005930")
        self.assertEqual(normalize_stk_cd("005930"), "005930")
        self.assertEqual(normalize_stk_cd("A0059301"), "005930")
        self.assertEqual(normalize_stk_cd("12345678"), "12345678")
        self.assertEqual(normalize_stk_cd(""), "")

    def test_reexported_from_stock_blacklist(self) -> None:
        from utils import stock_blacklist

        self.assertIs(stock_blacklist.normalize_stk_cd, normalize_stk_cd)


class FileIoTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_file_returns_deep_copy_of_default(self) -> None:
        default = {"items": []}
        data = file_io.load_json(self.dir / "none.json", default)
        data["items"].append(1)
        self.assertEqual(default, {"items": []})
        self.assertEqual(file_io.load_json(self.dir / "none.json"), {})

    def test_corrupt_file_logs_and_returns_default(self) -> None:
        path = self.dir / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertLogs("ai_stock.file_io", level="WARNING") as logs:
            self.assertEqual(file_io.load_json(path, {"ok": False}), {"ok": False})
        self.assertIn("bad.json", logs.output[0])

    def test_save_roundtrip_atomic_no_tmp_left(self) -> None:
        path = self.dir / "sub" / "data.json"
        self.assertTrue(file_io.save_json(path, {"이름": "삼성전자", "n": 1}))
        self.assertEqual(file_io.load_json(path), {"이름": "삼성전자", "n": 1})
        self.assertIn("삼성전자", path.read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in path.parent.iterdir()], ["data.json"])

    def test_save_failure_keeps_original_and_returns_false(self) -> None:
        path = self.dir / "keep.json"
        file_io.save_json(path, {"v": 1})
        with self.assertLogs("ai_stock.file_io", level="ERROR"):
            self.assertFalse(file_io.save_json(path, {"v": object()}))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"v": 1})
        self.assertFalse((self.dir / "keep.json.tmp").exists())

    def test_replace_retries_transient_permission_error(self) -> None:
        path = self.dir / "retry.json"
        real_replace = file_io.os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError("locked by sync")
            return real_replace(src, dst)

        with mock.patch.object(file_io.os, "replace", side_effect=flaky), mock.patch.object(file_io, "_RETRY_SEC", (0,)):
            self.assertTrue(file_io.save_json(path, {"v": 2}))
        self.assertEqual(file_io.load_json(path), {"v": 2})

    def test_same_path_shares_lock(self) -> None:
        a = file_io.path_lock(self.dir / "x.json")
        b = file_io.path_lock(str(self.dir / "." / "x.json"))
        self.assertIs(a, b)
        self.assertIsNot(a, file_io.path_lock(self.dir / "y.json"))

    def test_concurrent_writers_and_readers_never_see_partial_file(self) -> None:
        path = self.dir / "race.json"
        file_io.save_json(path, {"writer": -1, "rows": []})
        broken = object()
        seen_broken = []

        def writer(i: int) -> None:
            for j in range(20):
                file_io.save_json(path, {"writer": i, "rows": list(range(j * 50))})

        def reader() -> None:
            for _ in range(40):
                data = file_io.load_json(path, broken)
                if data is broken or "writer" not in data:
                    seen_broken.append(data)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        threads += [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(seen_broken, [])
        self.assertIn(file_io.load_json(path)["writer"], range(4))


class JsonStoreIntegrationTest(unittest.TestCase):
    def test_reservations_default_not_shared_between_loads(self) -> None:
        from utils import reservations

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(reservations, "RESERVATIONS_FILE", Path(tmp) / "r.json"):
            rid, _, _ = reservations.add_reservation("09:00", "auto buy")
            self.assertEqual(rid, 1)
            self.assertEqual(len(reservations.list_reservations()), 1)
        self.assertEqual(reservations._DEFAULT, {"next_id": 1, "items": []})

    def test_direct_json_writers_now_atomic(self) -> None:
        """블랙리스트·매도 쿨다운·종목 목록 캐시도 file_io.save_json (임시 파일 → replace) 경유."""
        from utils import sell_cooldown, stock_blacklist, stock_lookup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(stock_blacklist, "_BLACKLIST_FILE", root / "bl.json"):
                stock_blacklist._save({"codes": ["A005930"]})
                self.assertEqual(stock_blacklist._load(), {"codes": ["005930"]})
            with mock.patch.object(sell_cooldown, "_TIMES_FILE", root / "cd.json"):
                sell_cooldown._save_times({"005930": "2026-10-25T10:00:00"})
                self.assertEqual(sell_cooldown._load_times(), {"005930": "2026-10-25T10:00:00"})
            with mock.patch.object(stock_lookup, "_CACHE_FILE", root / "idx.json"):
                stock_lookup._save_cache([{"code": "005930", "name": "삼성전자"}])
                self.assertEqual(stock_lookup._load_cache()["entries"][0]["name"], "삼성전자")
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["bl.json", "cd.json", "idx.json"])
            for module in (stock_blacklist, sell_cooldown, stock_lookup):
                self.assertIs(module.save_json, file_io.save_json)

    def test_settings_falls_back_to_defaults_when_corrupt(self) -> None:
        from utils import settings

        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "settings.json"
            bad.write_text("{broken", encoding="utf-8")
            with mock.patch.object(settings, "SETTINGS_FILE", bad), self.assertLogs("ai_stock.file_io", level="WARNING"):
                self.assertEqual(settings.load_settings(), file_io.load_json(settings.DEFAULT_FILE))


if __name__ == "__main__":
    unittest.main()
