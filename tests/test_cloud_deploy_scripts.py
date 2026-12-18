"""클라우드 자동 배포 스크립트 존재·안전장치·이모지 없음 검증."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLOUD_SH = ROOT / "scripts" / "cloud_update.sh"
INSTALL_SH = ROOT / "scripts" / "install_cloud_autodeploy.sh"
DEPLOY_PS1 = ROOT / "scripts" / "deploy_cloud.ps1"

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U00002700-\U000027BF"
    "\U0001F600-\U0001F64F"
    "\U00002600-\U000026FF"
    "]+"
)


class CloudDeployScriptsTest(unittest.TestCase):
    def test_scripts_exist(self) -> None:
        self.assertTrue(CLOUD_SH.is_file(), "cloud_update.sh missing")
        self.assertTrue(INSTALL_SH.is_file(), "install_cloud_autodeploy.sh missing")
        self.assertTrue(DEPLOY_PS1.is_file(), "deploy_cloud.ps1 missing")

    def test_cloud_update_safety(self) -> None:
        text = CLOUD_SH.read_text(encoding="utf-8")
        self.assertIn("flock", text)
        self.assertIn("py_compile", text)
        self.assertIn("git reset --hard", text)
        self.assertIn("--ff-only", text)
        self.assertIn("Rolled back", text)
        self.assertIn("cloud_deploy_notify", text)
        self.assertIn("notify_py success", text)
        # must not overwrite secrets via scp/rm of config.py
        self.assertNotRegex(text, r"\brm\b.*config/config\.py")
        self.assertNotRegex(text, r"\bscp\b.*config\.py")
        self.assertIn("config/config.py", text)  # documented as protected
        self.assertIn("settings.json", text)

    def test_install_timer(self) -> None:
        text = INSTALL_SH.read_text(encoding="utf-8")
        self.assertIn("ai-stock-autodeploy.timer", text)
        self.assertIn("OnUnitActiveSec=30s", text)
        self.assertNotIn("OnUnitActiveSec=2min", text)
        self.assertIn("cloud_update.sh", text)
        # +x 유실 시에도 oneshot이 돌도록 bash 래퍼 필수
        self.assertIn("ExecStart=/bin/bash /home/opc/ai-stock/scripts/cloud_update.sh", text)

    def test_cloud_update_restores_script_exec_bit(self) -> None:
        text = CLOUD_SH.read_text(encoding="utf-8")
        self.assertIn('chmod +x "${ROOT}/scripts/"*.sh', text)
        # mode-only local dirt must not block ff-only pull
        self.assertIn("git checkout -- scripts/", text)
        self.assertIn("ai-stock-dashboard", text)
        self.assertIn("dashboard/", text)
        self.assertIn("ensure_autodeploy_timer", text)
        self.assertIn("OnUnitActiveSec=30s", text)
        # telegram halt: pull ok, no service restart
        self.assertIn("server_halt.flag", text)
        self.assertIn("server_halted", text)
        self.assertIn("skipping ensure_autodeploy_timer", text)

    def test_deploy_ps1(self) -> None:
        text = DEPLOY_PS1.read_text(encoding="utf-8")
        self.assertIn("pytest", text)
        self.assertIn("git push origin main", text)
        self.assertIn("SyncSettings", text)
        self.assertIn("cloud_update.sh", text)
        self.assertIn("journalctl -u ai-stock", text)

    def test_no_emoji_in_scripts(self) -> None:
        for path in (CLOUD_SH, INSTALL_SH, DEPLOY_PS1):
            text = path.read_text(encoding="utf-8")
            m = _EMOJI_RE.search(text)
            self.assertIsNone(m, f"emoji in {path.name}: {m.group(0) if m else ''}")


if __name__ == "__main__":
    unittest.main()
