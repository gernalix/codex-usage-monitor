from __future__ import annotations

import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock

from codex_monitor.credentials import credential_path


class CredentialBoundaryTests(unittest.TestCase):
    def test_publisher_has_one_scoped_git_reference(self) -> None:
        units = Path(__file__).resolve().parents[1] / 'systemd'
        config = (units / 'codex-usage-publisher.service.d/90-1password-git.conf').read_text()
        self.assertIn('OP_GITHUB_REFERENCE=FEDORA_CODEX_USAGE_GITHUB_ENV', config)
        self.assertIn('--ref FEDORA_CODEX_USAGE_GITHUB_ENV --var GH_TOKEN=GITHUB_TOKEN -- /usr/bin/gh', config)
        self.assertNotIn('bws-credential', config)
        self.assertNotIn('FEDORA_GITHUB_ENV', config)
        self.assertIn('store|erase)', config)
        self.assertIn('quit=true', config)
        self.assertIn('GIT_TERMINAL_PROMPT=0', config)
        helper = runpy.run_path(str(units / 'codex-usage-publisher-gh'))
        with mock.patch.object(os, 'geteuid', return_value=1000), \
                mock.patch.object(Path, 'read_text', return_value='1000 1000 1\n'):
            self.assertTrue(helper['trusted_owner'](Path('/home'), 65534))
            self.assertFalse(helper['trusted_owner'](Path('/home/fixture'), 65534))
            self.assertFalse(helper['trusted_owner'](Path('/tmp'), 65534))
        with mock.patch.object(Path, 'read_text', return_value='0 0 4294967295\n'):
            self.assertFalse(helper['trusted_owner'](Path('/home'), 65534))
        args = ['repo', 'view', 'https://github.com/gernalix/codex-usage',
                '--json', 'visibility,isPrivate']
        self.assertTrue(helper['validate'](args))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(helper['main'](args), 64)
        with mock.patch.dict(os.environ, {'OP_GITHUB_REFERENCE': helper['REFERENCE']}, clear=True):
            for other in (['auth', 'token'], args + ['--web'],
                          [*args[:2], 'https://wrong.invalid/gernalix/codex-usage', *args[3:]],
                          [*args[:2], args[2] + '-other', *args[3:]]):
                self.assertEqual(helper['main'](other), 64)

    def test_systemd_credential_precedes_legacy_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            systemd = Path(temp) / "telegram.env"
            systemd.write_text("TOKEN=test\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": temp}, clear=False):
                self.assertEqual(
                    systemd,
                    credential_path("telegram.env", "/legacy/telegram.env"),
                )

    def test_missing_systemd_credential_uses_legacy_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": temp}, clear=False):
                self.assertEqual(
                    Path("/legacy/telegram.env"),
                    credential_path("telegram.env", "/legacy/telegram.env"),
                )

    def test_monitor_unit_uses_native_config_and_vault_telegram(self) -> None:
        unit = (
            Path(__file__).resolve().parents[1]
            / "systemd"
            / "codex-usage-monitor.service"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "LoadCredential=codex-usage-monitor.env:/home/daniele/.config/codex-usage-monitor/codex-usage-monitor.env",
            unit,
        )
        self.assertNotIn("LoadCredential=telegram.env:", unit)
        self.assertNotIn("bws-credential", unit)
        self.assertNotIn("bitwarden-env", unit)
        self.assertIn("Environment=CODEX_TELEGRAM_PROVIDER=1password", unit)
        self.assertIn("UnsetEnvironment=TELEGRAM_NOTIFY_CONFIG", unit)
        self.assertIn("LimitCORE=0", unit)
        self.assertNotIn("Environment=TELEGRAM_NOTIFY_CONFIG=", unit)

    def test_human_log_unit_uses_vault_telegram(self) -> None:
        unit = (Path(__file__).resolve().parents[1] / "systemd" / "codex-human-log.service").read_text()
        self.assertNotIn("LoadCredential=telegram.env:", unit)
        self.assertNotIn("bws-credential", unit)
        self.assertNotIn("bitwarden-env", unit)
        self.assertIn("Environment=CODEX_TELEGRAM_PROVIDER=1password", unit)
        self.assertIn("UnsetEnvironment=TELEGRAM_NOTIFY_CONFIG", unit)
        self.assertIn("LimitCORE=0", unit)


if __name__ == "__main__":
    unittest.main()
