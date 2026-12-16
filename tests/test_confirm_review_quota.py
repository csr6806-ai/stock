"""승인 번호 선택 · AI 전문가 그룹 검토 · LLM 한도 초과 SKIP 검증.
python -m unittest tests.test_confirm_review_quota"""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import httpx

from telegram.confirm_select import parse_selection, pick
from trading import expert_review as er
from utils import gemini


def _resp(status: int, message: str = "", headers: dict | None = None) -> SimpleNamespace:
    body = {"error": {"message": message}} if message else {"candidates": [{"content": {"parts": [{"text": "[]"}]}}]}
    return SimpleNamespace(
        status_code=status,
        json=lambda: body,
        text=json.dumps(body),
        headers=headers or {},
        raise_for_status=lambda: None,
        is_error=status >= 400,
    )


class SelectionTest(unittest.TestCase):
    def test_forms(self) -> None:
        self.assertEqual(parse_selection("y", 3).indices, [0, 1, 2])
        self.assertEqual(parse_selection("2", 3).indices, [1])
        self.assertEqual(parse_selection("1,3", 3).indices, [0, 2])
        self.assertEqual(parse_selection("1 3", 3).indices, [0, 2])
        self.assertEqual(parse_selection("1-2", 3).indices, [0, 1])
        self.assertEqual(parse_selection("2번", 3).indices, [1])
        self.assertEqual(parse_selection("n", 3).kind, "cancel")

    def test_korean_voice_and_fullwidth_yes(self) -> None:
        from telegram.confirm_select import normalize_confirm_text

        for raw in ("예", "네", "응", "ｙ", "Y!", "예.", "승인", "ㅇㅋ"):
            self.assertEqual(parse_selection(raw, 2).kind, "all", raw)
        for raw in ("아니", "취소", "ㄴㄴ", "Ｎ"):
            self.assertEqual(parse_selection(raw, 2).kind, "cancel", raw)
        self.assertEqual(normalize_confirm_text("Ｙ！"), "y")

    def test_out_of_range_keeps_pending(self) -> None:
        sel = parse_selection("5", 3)
        self.assertEqual(sel.kind, "invalid")
        self.assertIn("1~3", sel.error)

    def test_stock_code_and_commands_are_not_numbers(self) -> None:
        self.assertEqual(parse_selection("005930", 3).kind, "none")
        self.assertEqual(parse_selection("buy 005930 10", 3).kind, "none")

    def test_pick_keeps_order(self) -> None:
        chosen, rest = pick(["a", "b", "c"], parse_selection("3,1", 3))
        self.assertEqual((chosen, rest), (["a", "c"], ["b"]))


class ListenerEditIgnoreTest(unittest.TestCase):
    def test_edited_message_ignored(self) -> None:
        from telegram.listener import get_message

        self.assertIsNone(get_message({"edited_message": {"text": "y", "chat": {"id": 1}}}))
        self.assertEqual(get_message({"message": {"text": "y"}})["text"], "y")


class NlPendingSameRequestTest(unittest.TestCase):
    def test_same_request_helper(self) -> None:
        from telegram.message_handler import _same_pending_request

        self.assertTrue(_same_pending_request("삼성전자 1주 매수", "삼성전자 1주 매수"))
        self.assertTrue(_same_pending_request("삼성전자 1주 매수", "삼성전자 1주  매수"))
        self.assertFalse(_same_pending_request("y", "삼성전자 1주 매수"))

    def test_buy_confirm_ambiguous_keeps_pending(self) -> None:
        from telegram.commands import buy as buy_mod

        buy_mod._pending_buys.clear()
        buy_mod._pending_buys.append((1e18, "buy 005930 1"))
        sent: list[str] = []
        with mock.patch("telegram.tel_send.send_message", side_effect=lambda m: sent.append(m)):
            self.assertTrue(buy_mod.handle_buy_confirmation("삼성전자 매수해줘"))
        self.assertEqual(len(buy_mod._pending_buys), 1)
        self.assertTrue(any("대기" in m for m in sent))
        buy_mod._pending_buys.clear()


class QuotaTest(unittest.TestCase):
    def setUp(self) -> None:
        gemini.reset_quota_state()
        self.notified: list[str] = []
        gemini.set_quota_notifier(self.notified.append)
        self.keys = [
            mock.patch.object(gemini, "configured_google_ai_api_keys", return_value=["k"]),
            mock.patch.object(gemini, "pick_google_ai_api_key", return_value="k"),
        ]
        for p in self.keys:
            p.start()

    def tearDown(self) -> None:
        for p in self.keys:
            p.stop()
        gemini.set_quota_notifier(None)
        gemini.reset_quota_state()

    def test_all_429_marks_quota_and_skips_next_call(self) -> None:
        quota = _resp(429, "Quota exceeded for metric ... Please retry in 41.5s.")
        with mock.patch.object(gemini.http_gate, "post", return_value=quota) as post:
            payload, error = gemini.post_gemini({"contents": []})
            self.assertIsNone(payload)
            self.assertTrue(gemini.is_quota_error(error))
            calls = post.call_count
            payload2, error2 = gemini.post_gemini({"contents": []})
            self.assertTrue(gemini.is_quota_error(error2))
            self.assertEqual(post.call_count, calls)  # 쿨다운 중에는 Google 에 보내지 않음
        self.assertEqual(len(self.notified), 1)  # 알림은 한 번만

    def test_mixed_503_is_not_quota(self) -> None:
        responses = iter([_resp(429, "quota"), _resp(503, "overloaded")] + [_resp(429, "quota")] * 10)
        with mock.patch.object(gemini.http_gate, "post", side_effect=lambda *a, **k: next(responses)):
            _, error = gemini.post_gemini({"contents": []})
        self.assertFalse(gemini.is_quota_error(error))
        self.assertIsNone(gemini.quota_blocked())
        self.assertEqual(self.notified, [])

    def test_async_round_stops_on_quota(self) -> None:
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(429, json={"error": {"message": "Quota exceeded ... PerDay"}})

        real_client = httpx.AsyncClient
        with mock.patch.object(
            gemini.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
        ):
            _, error = asyncio.run(gemini.post_gemini_async({"contents": []}, models=("m1", "m2"), rounds=3))
        self.assertTrue(gemini.is_quota_error(error))
        self.assertEqual(calls["n"], 2)  # 한 바퀴만 돌고 재시도 안 함

    def test_cooldown_timing(self) -> None:
        now = 1_000_000.0
        self.assertEqual(gemini.quota_until_for("retry in 120s", 120.0, now), now + 120)
        self.assertEqual(gemini.quota_until_for("x", 5.0, now), now + gemini.QUOTA_MIN_COOLDOWN_SEC)
        self.assertGreater(gemini.quota_until_for("limit PerDay", None, now), now + gemini.QUOTA_MIN_COOLDOWN_SEC)


class ExpertReviewTest(unittest.TestCase):
    ITEMS = [er.ReviewItem("005930", "삼성전자(005930)", er.SIDE_SELL, "1/3 매도", ["위험 72점"])]

    def test_parse_response(self) -> None:
        text = json.dumps([
            {
                "key": "005930",
                "opinions": [
                    {"role": "RISK", "stance": "AGREE", "comment": "손실 확대 위험"},
                    {"role": "QUANT", "stance": "NEUTRAL", "comment": "점수 경계"},
                    {"role": "TRADER", "stance": "DISAGREE", "comment": "반등 여지"},
                ],
                "summary": "1/3 축소 타당",
                "verdict": "CAUTION",
                "confidence": 140,
            },
            {"key": "999999", "opinions": [], "summary": "", "verdict": "APPROVE", "confidence": 50},
        ])
        out = er.parse_response(text, {"005930"})
        self.assertEqual(list(out), ["005930"])
        v = out["005930"]
        self.assertEqual((v.verdict, v.confidence), ("CAUTION", 100))
        self.assertEqual([o.role for o in v.opinions], ["QUANT", "RISK", "TRADER"])
        lines = er.ReviewResult(out).lines_for("005930")
        self.assertIn("조건부", lines[0])

    def test_quota_error_skips_review(self) -> None:
        quota_msg = f"{gemini.QUOTA_ERROR_PREFIX} 한도 다 참"

        async def fake(*a, **k):
            return None, quota_msg

        with mock.patch.object(er, "post_gemini_async", fake), mock.patch(
            "utils.settings.get_expert_review", return_value={"enabled": True, "timeout_sec": 5}
        ):
            result = er.review_orders(self.ITEMS)
        self.assertTrue(result.quota_skipped)
        self.assertEqual(result.lines_for("005930"), [])
        self.assertIn("SKIP", result.footer())

    def test_success_payload(self) -> None:
        row = {"key": "005930", "opinions": [], "summary": "실행", "verdict": "APPROVE", "confidence": 70}
        payload = {"candidates": [{"content": {"parts": [{"text": json.dumps([row])}]}}]}

        async def fake(*a, **k):
            return payload, None

        with mock.patch.object(er, "post_gemini_async", fake), mock.patch(
            "utils.settings.get_expert_review", return_value={"enabled": True, "timeout_sec": 5}
        ):
            result = er.review_orders(self.ITEMS)
        self.assertEqual(result.skipped, "")
        self.assertEqual(result.verdicts["005930"].verdict, "APPROVE")


class SellSelectionFlowTest(unittest.TestCase):
    def test_number_sells_only_selected(self) -> None:
        from telegram.commands import sell_cmd

        orders = [SimpleNamespace(label=f"종목{i}", code=f"00000{i}") for i in (1, 2, 3)]
        with (
            mock.patch.object(sell_cmd.auto_sell, "has_pending", return_value=True),
            mock.patch.object(sell_cmd.auto_sell, "pending_snapshot", return_value=list(orders)),
            mock.patch.object(sell_cmd.auto_sell, "take_pending", return_value=list(orders)),
            mock.patch.object(sell_cmd, "send_message") as sent,
            mock.patch.object(sell_cmd.threading, "Thread") as thread,
        ):
            self.assertTrue(sell_cmd.handle_sell_confirmation("1,3"))
        executed = thread.call_args.kwargs["args"][0]
        self.assertEqual([o.label for o in executed], ["종목1", "종목3"])
        self.assertIn("나머지 1건 취소", sent.call_args.args[0])

    def test_invalid_number_keeps_pending(self) -> None:
        from telegram.commands import sell_cmd

        orders = [SimpleNamespace(label="종목1", code="000001")]
        with (
            mock.patch.object(sell_cmd.auto_sell, "has_pending", return_value=True),
            mock.patch.object(sell_cmd.auto_sell, "pending_snapshot", return_value=orders),
            mock.patch.object(sell_cmd.auto_sell, "take_pending") as take,
            mock.patch.object(sell_cmd, "send_message"),
        ):
            self.assertTrue(sell_cmd.handle_sell_confirmation("4"))
        take.assert_not_called()


if __name__ == "__main__":
    unittest.main()
