"""키움 vs 한투 로그인 패리티 — 캐시 복원·ensure·갱신 모드.  python -m unittest tests.test_kis_login_parity"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from kis import kis_account, kis_auth, kis_client, kis_session
from kis.kis_config import KisCredentials
from kis.kis_session import TokenCacheRow, cache_put

_FAKE = KisCredentials(
    "paper",
    "https://openapivts.koreainvestment.com:29443",
    "ws://x",
    "app",
    "sec",
    "50123456",
    "01",
    "",
)


class EnsureSessionTest(unittest.TestCase):
    def tearDown(self) -> None:
        kis_session.clear_session()

    def test_ensure_restores_from_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kis_token_cache.json"
            with mock.patch.object(kis_session, "token_cache_path", return_value=path):
                exp = (datetime.now() + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
                cache_put("paper", TokenCacheRow("cached-tok", exp, datetime.now().isoformat(timespec="seconds")))
                with (
                    mock.patch("kis.kis_session.load_credentials", return_value=_FAKE),
                    mock.patch("kis.kis_config.validate_credentials", return_value=None),
                    mock.patch("kis.kis_auth.issue_access_token") as issue,
                    mock.patch.object(
                        kis_account,
                        "inquire_balance_summary",
                        return_value=kis_account.BalanceSummary(0, 0, 0, 0, 0.0, 0),
                    ),
                ):
                    kis_session.clear_session()
                    mode = kis_auth.ensure_session(mode="paper")
                    self.assertEqual(mode, "paper")
                    self.assertTrue(kis_session.is_logged_in())
                    self.assertEqual(kis_session.get_token(), "cached-tok")
                    issue.assert_not_called()

    def test_ensure_force_reissue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kis_token_cache.json"
            with mock.patch.object(kis_session, "token_cache_path", return_value=path):
                with (
                    mock.patch("kis.kis_session.load_credentials", return_value=_FAKE),
                    mock.patch("kis.kis_config.validate_credentials", return_value=None),
                    mock.patch(
                        "kis.kis_auth.issue_access_token",
                        return_value=("new", datetime.now() + timedelta(hours=20)),
                    ) as issue,
                    mock.patch.object(
                        kis_account,
                        "inquire_balance_summary",
                        return_value=kis_account.BalanceSummary(1, 0, 0, 0, 0.0, 0),
                    ),
                ):
                    kis_auth.ensure_session(mode="paper", force_reissue=True)
                    issue.assert_called()
                    self.assertEqual(kis_session.get_token(), "new")


class RenewalModeTest(unittest.TestCase):
    def test_resolve_last_uses_active(self) -> None:
        with (
            mock.patch("kis.kis_auth.get_kis", return_value={"auto_renewal": True, "renewal_mode": "last", "default_mode": "paper"}),
            mock.patch("kis.kis_auth.get_mode", return_value="real"),
        ):
            self.assertEqual(kis_auth.resolve_renewal_mode(), "real")

    def test_resolve_off(self) -> None:
        with mock.patch("kis.kis_auth.get_kis", return_value={"auto_renewal": False}):
            self.assertIsNone(kis_auth.resolve_renewal_mode())


class ReauthRequestTest(unittest.TestCase):
    def test_expired_token_triggers_reauth_once(self) -> None:
        calls = {"n": 0}
        expired = '{"rt_cd":"1","msg_cd":"EGW00123","msg1":"expired token EGW00123"}'.encode()
        ok = b'{"rt_cd":"0","output":{}}'

        def fake_urlopen(req, timeout=60):
            calls["n"] += 1

            class Resp:
                headers: dict = {}

                def __init__(self, raw: bytes):
                    self._raw = raw

                def read(self):
                    return self._raw

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            return Resp(expired if calls["n"] == 1 else ok)

        with (
            mock.patch("kis.kis_client.get_credentials", return_value=_FAKE),
            mock.patch("kis.kis_client.get_token", return_value="old"),
            mock.patch("kis.kis_client.get_mode", return_value="paper"),
            mock.patch("kis.kis_client._throttle"),
            mock.patch("urllib.request.urlopen", side_effect=fake_urlopen),
            mock.patch("kis.kis_auth.ensure_session") as ens,
        ):
            ens.return_value = "paper"
            out = kis_client._request("GET", "/x", tr_id="TTTC8434R", retries=2)
            self.assertEqual(out.get("rt_cd"), "0")
            ens.assert_called_once()
            self.assertTrue(ens.call_args.kwargs.get("force_reissue"))


class FormatRenewalTest(unittest.TestCase):
    def test_renewal_message(self) -> None:
        from kis.kis_auth import LoginResult, format_renewal_message

        bal = kis_account.BalanceSummary(1_000_000, 0, 0, 0, 0.0, 2)
        text = format_renewal_message(
            LoginResult("paper", "https://openapivts.koreainvestment.com:29443", True, datetime(2026, 12, 15, 9, 0), bal)
        )
        self.assertIn("한투 모의투자 토큰 갱신", text)
        self.assertIn("1,000,000원", text)


if __name__ == "__main__":
    unittest.main()
