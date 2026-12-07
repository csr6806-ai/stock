"""삼성증권 잔고 엑셀 파서·다계좌 병합.  python -m unittest tests.test_samsung_balance"""

import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from trading.external_account import merge_lots
from trading.samsung_balance import parse_samsung_balance

HEADER = ["구분", "종목명", "평가손익", "수익률", "잔고", "가능", "손익분기", "현재가", "매수평균", "매수금액", "평가금액", "매수수수료", "구분"]


def _write(path: Path, account: str, total_cost: int, rows: list[tuple]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "잔고"
    ws.append(["계좌번호", "비용반영"])
    ws.append([account, "반영"])
    ws.append(["평가손익", "총매수금액", "추정자산", "수익률", "총평가금액", "실현손익"])
    ws.append([0, total_cost, 0, 0, 0, 0])
    ws.append(HEADER)
    for name, qty, price, avg, cost in rows:
        ws.append([None, name, 0, 0, qty, qty, avg, price, avg, cost, qty * price, 10, "일반"])
    ws.append([None, None])
    wb.save(path)


class ParserTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_and_verify_totals(self) -> None:
        path = self.dir / "a.xlsx"
        _write(path, "0000000000-01 [종합] 홍길동", 511312, [("LG", 5, 102600, 100914, 504572), ("ETF X", 1, 6540, 6740, 6740)])
        sheet = parse_samsung_balance(path)
        self.assertEqual(sheet.account, "0000000000-01 [종합] 홍길동")
        self.assertEqual([r.name for r in sheet.rows], ["LG", "ETF X"])
        self.assertTrue(sheet.cost_matches)
        self.assertAlmostEqual(sheet.rows[0].lot().avg_price, 504572 / 5)

    def test_mismatch_detected(self) -> None:
        path = self.dir / "b.xlsx"
        _write(path, "x", 999, [("LG", 5, 102600, 100914, 504572)])
        self.assertFalse(parse_samsung_balance(path).cost_matches)

    def test_missing_header(self) -> None:
        path = self.dir / "c.xlsx"
        wb = Workbook()
        wb.active.append(["아무", "내용"])
        wb.save(path)
        with self.assertRaises(ValueError):
            parse_samsung_balance(path)

    def test_cross_account_merge(self) -> None:
        a, b = self.dir / "a.xlsx", self.dir / "b.xlsx"
        _write(a, "A", 6740, [("TIGER 미국30년", 1, 6540, 6740, 6740)])
        _write(b, "B", 7488566, [("TIGER 미국30년", 1114, 6540, 6722, 7488566)])
        lots = [r.lot() for p in (a, b) for r in parse_samsung_balance(p).rows]
        for lot in lots:
            lot.code = "476550"
        merged = merge_lots(lots)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].qty, 1115)
        self.assertAlmostEqual(merged[0].cost, 6740 + 7488566)


if __name__ == "__main__":
    unittest.main()
