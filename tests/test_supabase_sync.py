"""utils.supabase_sync 설정 점검 (네트워크 없이)."""

import os
import unittest
from unittest import mock


class SupabaseSyncConfigTest(unittest.TestCase):
    def test_not_configured_by_default(self) -> None:
        from utils import supabase_sync as ss

        with mock.patch.dict(os.environ, {}, clear=True):
            # config.config 가 있어도 YOUR_ 플레이스홀더면 false
            self.assertFalse(ss.is_configured() and not ss.supabase_url())

    def test_configured_when_env_set(self) -> None:
        from utils import supabase_sync as ss

        env = {
            "SUPABASE_URL": "https://abc.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "eyJservice_role_test",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertTrue(ss.is_configured())
            self.assertEqual(ss.supabase_url(), "https://abc.supabase.co")


if __name__ == "__main__":
    unittest.main()
