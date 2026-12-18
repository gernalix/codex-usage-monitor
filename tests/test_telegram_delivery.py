from __future__ import annotations

import json
import os
import subprocess
import unittest
from unittest import mock

import codex_human_log as log
from codex_monitor import telegram_delivery as delivery
from codex_monitor.capsules.quota import implementation as quota


def entry(priority="normale"):
    return {"project": "test", "chat_id": "synthetic",
            "report": {"priorita": priority, "novita": "sample", "azione_utente": "nessuna"}}


class DeferredDeliveryTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {
            delivery.SWITCH: "1password", "BWS_ACCESS_TOKEN": "sample", "OP_SERVICE_ACCOUNT_TOKEN": "sample",
            "TELEGRAM_NOTIFY_CONFIG": "ignored", "TELEGRAM_BOT_TOKEN": "ignored",
            "CREDENTIALS_DIRECTORY": "/not-used", "PYTHONPATH": "/not-used",
        })
        env.start()
        self.addCleanup(env.stop)
        process = mock.patch.object(subprocess, "run")
        self.run_process = process.start()
        self.addCleanup(process.stop)
        self.run_process.return_value.returncode = 0

    def test_idle_urgent_disabled_and_blank_skip_vault(self):
        self.assertEqual(log.notify(entry(), telegram=True, fedora=False), {})
        self.assertEqual(log.notify(entry("urgente"), telegram=False, fedora=False), {})
        self.assertFalse(delivery.deliver("   ", "demo"))
        self.run_process.assert_not_called()

    def test_human_log_uses_single_scoped_child_after_filter(self):
        self.assertEqual(log.notify(entry("urgente"), telegram=True, fedora=False), {"telegram": True})
        self.run_process.assert_called_once()
        (cmd,), kwargs = self.run_process.call_args
        self.assertEqual(cmd[:3], ["/usr/bin/python3", "-I", "-B"])
        self.assertTrue(cmd[3].endswith("/.local/lib/1password-workflows/current/codex_telegram.py"))
        self.assertEqual(cmd[4:], ["--send"])
        self.assertNotIn("bws-credential", str(cmd))
        self.assertNotIn("sample", " ".join(cmd))
        self.assertIn("sample", json.loads(kwargs["input"])[1])
        self.assertTrue(set(kwargs["env"]).isdisjoint({
            "BWS_ACCESS_TOKEN", "OP_SERVICE_ACCOUNT_TOKEN", "TELEGRAM_BOT_TOKEN",
            "CREDENTIALS_DIRECTORY", "TELEGRAM_NOTIFY_CONFIG", "PYTHONPATH",
        }))
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)

    def test_quota_disabled_or_no_events_never_accesses_provider(self):
        cfg = mock.Mock(telegram_enabled=False)
        with mock.patch.object(quota, "build_notification_events", return_value=[]) as build:
            quota.dispatch_notifications(cfg, mock.Mock(), 1)
            build.assert_not_called()
            cfg.telegram_enabled = True
            quota.dispatch_notifications(cfg, mock.Mock(), 1)
        self.run_process.assert_not_called()

    def test_quota_dedup_and_preview_do_not_resolve(self):
        cfg = mock.Mock(telegram_enabled=True)
        with mock.patch.object(quota, "build_notification_events",
                               return_value=[("key", "kind", "title", "body")]), \
             mock.patch.object(quota, "notification_recently_sent", side_effect=[True, False]):
            quota.dispatch_notifications(cfg, mock.Mock(), 1)
            quota.dispatch_notifications(cfg, mock.Mock(), 2, dry_run=True)
        self.run_process.assert_not_called()

    def test_failure_does_not_replay_or_fall_back(self):
        self.run_process.return_value.returncode = 1
        self.assertFalse(log.notify(entry("blocco"), telegram=True, fedora=False)["telegram"])
        self.run_process.assert_called_once()
        self.run_process.reset_mock()
        self.run_process.side_effect = subprocess.TimeoutExpired(["demo"], 1)
        with self.assertRaisesRegex(RuntimeError, "^Telegram delivery failed"):
            quota.send_telegram(mock.Mock(), "title", "body")
        self.run_process.assert_called_once()

    def test_unknown_provider_cannot_fall_back_to_legacy(self):
        with mock.patch.dict(os.environ, {delivery.SWITCH: "wrong"}):
            self.assertFalse(log.notify(entry("urgente"), telegram=True, fedora=False)["telegram"])
            with self.assertRaises(RuntimeError):
                quota.send_telegram(mock.Mock(), "title", "body")
        self.run_process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
