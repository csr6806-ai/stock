"""타사 계좌 잔고 병합·평가·명령.  python -m unittest tests.test_external_account"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading import external_account as ea
from trading.report_format import format_external_account_report
from trading.watchlist_manager import Quote


class MergeTest(unittest.TestCase):
    def test_weighted_average_merge(self) -> None:
        lots = [
            ea.Lot("카카오", 500, 48000, "035720"),
            ea.Lot("삼성전자", 182, 55722, "005930"),
            ea.Lot("카카오", 381, 52000, "035720"),
        ]
        out = ea.merge_lots(lots)
        self.assertEqual([h.code for h in out], ["035720", "005930"])
        kakao = out[0]
        self.assertEqual(kakao.qty, 881)
        self.assertAlmostEqual(kakao.avg_price, (500 * 48000 + 381 * 52000) / 881)

    def test_parse_line(self) -> None:
        lot = ea.parse_lot_line("삼성전자 182 55,722")
        self.assertEqual((lot.name, lot.qty, lot.avg_price, lot.code), ("삼성전자", 182, 55722.0, ""))
        self.assertEqual(ea.parse_lot_line("5930|10|61000").code, "005930")
        self.assertIsNone(ea.parse_lot_line("# 리스트 1"))
        for bad in ("삼성전자 182", "삼성전자 1.5 55722", "삼성전자 -1 55722"):
            with self.assertRaises(ValueError, msg=bad):
                ea.parse_lot_line(bad)


class _TmpStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ea.ExternalAccountManager(Path(self._tmp.name) / "external_accounts.json")
        self._patch = mock.patch.object(ea, "manager", self.store)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()


class StoreTest(_TmpStore):
    def test_update_holding(self) -> None:
        self.store.replace("한투", [ea.Lot("카카오", 500, 48000, "035720")])
        updated = self.store.update_holding("한투", "035720", qty=400)
        self.assertEqual(updated.qty, 400)
        self.assertEqual(updated.avg_price, 48000)
        updated = self.store.update_holding("한투", "035720", qty=300, avg_price=51000)
        self.assertEqual((updated.qty, updated.avg_price), (300, 51000))
        self.store.update_holding("한투", "035720", qty=0)
        self.assertEqual(self.store.holdings("한투"), [])

    def test_replace_add_remove(self) -> None:
        self.store.replace("한투", [ea.Lot("카카오", 500, 48000, "035720")], broker="한국투자증권")
        self.store.add("한투", [ea.Lot("카카오", 381, 52000, "035720"), ea.Lot("삼성전자", 182, 55722, "005930")])
        rows = {h.code: h for h in self.store.holdings("한투")}
        self.assertEqual(rows["035720"].qty, 881)
        self.assertEqual(self.store.info("한투")["broker"], "한국투자증권")
        raw = json.loads(self.store.path.read_text(encoding="utf-8"))
        raw["accounts"]["한투"]["cash"] = {"deposit_krw": 7036283}
        self.store.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        self.store.replace("한투", [ea.Lot("카카오", 10, 48000, "035720")], broker="한국투자증권")
        kept = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(kept["accounts"]["한투"]["cash"]["deposit_krw"], 7036283)
        self.assertEqual(self.store.find(" 한투 "), "한투")
        self.assertIsNone(self.store.find("미래"))
        self.store.remove("한투", "005930")
        self.assertEqual([h.code for h in self.store.holdings("한투")], ["035720"])


class EvaluateTest(_TmpStore):
    def test_totals_and_sort(self) -> None:
        self.store.replace(
            "한투",
            [
                ea.Lot("LG", 1, 10000, "003550"),
                ea.Lot("삼성전자", 100, 50000, "005930"),
                ea.Lot("카카오", 10, 40000, "035720"),
                ea.Lot("X", 1, 1000, "000001"),
            ],
        )
        prices = {
            "003550": (15000, 0.0, ""),
            "005930": (60000, 1.5, ""),
            "035720": (30000, -2.0, ""),
            "000001": (0, None, "시세 없음"),
        }

        def fake_quotes(host, items):
            return [Quote(i, *prices[i.code]) for i in items]

        with mock.patch.object(ea, "quote_items", fake_quotes):
            pf = ea.calculate_external_portfolio("한투", "host")
        # 수익률은 LG(+50%)가 가장 높지만 평가금액 순이라 삼성전자가 1위, 조회 실패는 맨 뒤
        self.assertEqual([p.holding.code for p in pf.positions], ["005930", "035720", "003550", "000001"])
        self.assertEqual(pf.total_cost, 5_000_000 + 400_000 + 10_000)
        self.assertEqual(pf.total_value, 6_000_000 + 300_000 + 15_000)
        self.assertEqual(pf.total_pnl, 905_000)
        self.assertAlmostEqual(pf.weight_pct(pf.positions[0]), 6_000_000 / 6_315_000 * 100)
        self.assertEqual(pf.weight_pct(pf.positions[-1]), 0.0)
        self.assertAlmostEqual(sum(pf.weight_pct(p) for p in pf.positions), 100.0)
        text = format_external_account_report(pf)
        self.assertIn("[1] [한투] 실시간 계좌 종합 관리", text)
        self.assertIn("* 총 평가손익: +905,000원 (+16.73%)", text)
        self.assertIn("[보유 종목 현황] (비중 높은 순)", text)
        self.assertIn(
            "1. 삼성전자 [비중: 95.01%]\n"
            " - 보유 수량: 100주 / 매입가: 50,000원 / 현재가: 60,000원 (당일 +1.50%)\n"
            " - 손익: 1,000,000원 / 수익률: 20.0000% / 평가 6,000,000원\n",
            text,
        )
        self.assertIn(" - 손익: -100,000원 / 수익률: -25.0000%", text)
        self.assertIn("4. X [현재가 조회 실패: 시세 없음]", text)
        self.assertNotIn("005930", text)
        self.assertIn("현재가 조회 실패 1종목은 합계에서 제외", text)
        self.assertNotIn("[AI 계좌 종합 점검 결과]", text)

    def test_unknown_account(self) -> None:
        with self.assertRaises(ea.ExternalAccountError):
            ea.calculate_external_portfolio("없는계좌", "host")


class CommandTest(_TmpStore):
    def setUp(self) -> None:
        super().setUp()
        from telegram.commands import watch_real_cmd

        self.cmd = watch_real_cmd
        self._p2 = mock.patch.object(watch_real_cmd, "manager", self.store)
        self._p3 = mock.patch.object(watch_real_cmd, "_resolve", lambda q: ("035720", "카카오"))
        self._p2.start()
        self._p3.start()

    def tearDown(self) -> None:
        self._p3.stop()
        self._p2.stop()
        super().tearDown()

    def test_set_and_qty(self) -> None:
        from telegram.commands.watch_cmd import handle_watch

        handle_watch("watch real 한투 add 카카오 500 48000")
        msg = handle_watch("watch real 한투 set 카카오 400 49000")
        self.assertIn("수량 500 → 400", msg)
        self.assertIn("48,000 → 49,000", msg)
        msg = handle_watch("watch real 한투 qty 카카오 350")
        self.assertIn("수량 400 → 350", msg)
        self.assertIn("평단 49,000 유지", msg)

    def test_add_merges_and_routes(self) -> None:
        from telegram.commands.watch_cmd import handle_watch

        first = handle_watch("/watch real 한투 add 카카오 500 48,000")
        self.assertIn("[OK]", first)
        second = handle_watch("watch real 한투 add 카카오 381 52000")
        self.assertIn("수량 500 -> 881", second)
        self.assertIn("가중평균", handle_watch("watch real 한투 add 카카오 1 50000"))
        self.assertIn("1. 카카오 (035720) - 수량 882", handle_watch("watch real 한투 list"))

    def test_errors(self) -> None:
        self.assertTrue(self.cmd.handle_watch_real("한투 add 카카오 abc 1").startswith("[ERR]"))
        self.assertTrue(self.cmd.handle_watch_real("없는계좌 list").startswith("[ERR]"))
        self.assertIn("등록된 타사 계좌가 없습니다", self.cmd.handle_watch_real(""))


if __name__ == "__main__":
    unittest.main()
