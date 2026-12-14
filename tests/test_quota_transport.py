"""Offline fixtures for transient Codex account/rateLimits/read failures."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from codex_monitor.capsules.quota import implementation as quota


SEND_FAILURE = ("failed to fetch codex rate limits: error sending request for url "
                "(https://example.invalid/quota?fixture=private)")
PAYLOAD = {"rateLimits": {"primary": {"windowDurationMins": 10080}}}


def failure(request_id, message=SEND_FAILURE, code=-32603):
    return {"id": request_id, "error": {"code": code, "message": message}}


class QuotaTransportTests(unittest.TestCase):
    def setUp(self):
        self.peer = quota.StdioClient(Mock(), timeout=45)
        self.peer.send_json = Mock()
        self.peer.receive_json = Mock()
        self.clock = 100.0
        self.timer = Mock(monotonic=lambda: self.clock, sleep=Mock(side_effect=self.advance))
        mock = patch.object(quota, "time", self.timer)
        mock.start()
        self.addCleanup(mock.stop)

    def advance(self, seconds):
        self.clock += seconds

    def sent(self):
        return [(c.args[0]["id"], c.args[0]["method"]) for c in self.peer.send_json.call_args_list]

    def test_one_child_one_handshake_only_the_read_is_repeated(self):
        self.peer.receive_json.side_effect = [
            {"id": 1, "result": {}}, failure(2), {"id": 2, "result": {"stale": True}},
            {"method": "notice"}, {"id": 3, "result": PAYLOAD},
        ]
        manager = Mock()
        cfg = SimpleNamespace(startup_timeout_sec=12, source_timeout_sec=45)
        self.peer.timeout = cfg.startup_timeout_sec
        with patch.object(quota, "AppServerManager", return_value=manager) as make, \
                patch.object(quota.StdioClient, "__enter__", return_value=self.peer), \
                patch.object(quota.StdioClient, "__exit__", return_value=False), \
                self.assertLogs(level="WARNING") as logs:
            self.assertEqual(quota.read_rate_limits(cfg), PAYLOAD)
        make.assert_called_once_with(cfg)
        manager.ensure_ready.assert_called_once_with()
        manager.stop.assert_called_once_with()
        self.assertEqual([c.args[0].get("id") for c in self.peer.send_json.call_args_list], [1, None, 2, 3])
        self.assertEqual([c.args[0]["method"] for c in self.peer.send_json.call_args_list],
                         ["initialize", "initialized", "account/rateLimits/read", "account/rateLimits/read"])
        self.timer.sleep.assert_called_once_with(2)
        self.assertNotIn("example.invalid", str(logs.output))
        self.assertNotIn("private", str(logs.output))
        self.assertEqual([c.kwargs["deadline"] for c in self.peer.receive_json.call_args_list],
                         [112, 145, 145, 145, 145])

    def test_third_failure_remains_an_error_without_leaking_upstream_url(self):
        self.peer.receive_json.side_effect = [failure(i) for i in (2, 3, 4)]
        with self.assertLogs(level="WARNING"), self.assertRaises(quota.SourceError) as exc:
            quota._read_limits_with_retry(self.peer)
        self.assertNotIn("example.invalid", str(exc.exception))
        self.assertEqual(self.sent(), [(i, "account/rateLimits/read") for i in (2, 3, 4)])
        self.assertEqual(self.timer.sleep.call_args_list, [call(2), call(6)])

    def test_second_retry_can_succeed_inside_original_deadline(self):
        self.peer.receive_json.side_effect = [failure(2), failure(3), {"id": 4, "result": PAYLOAD}]
        with self.assertLogs(level="WARNING"):
            self.assertEqual(quota._read_limits_with_retry(self.peer), PAYLOAD)
        self.assertEqual(self.timer.sleep.call_args_list, [call(2), call(6)])
        self.assertEqual(self.peer.receive_json.call_args_list, [call(deadline=145)] * 3)

    def test_not_enough_budget_does_not_sleep_or_send_again(self):
        self.peer.timeout = 2.5
        self.peer.receive_json.return_value = failure(2)
        with self.assertRaises(quota.SourceError):
            quota._read_limits_with_retry(self.peer)
        self.timer.sleep.assert_not_called()
        self.assertEqual(len(self.sent()), 1)

    def test_expired_deadline_after_sleep_does_not_issue_another_request(self):
        self.timer.sleep.side_effect = lambda _: self.advance(60)
        self.peer.receive_json.return_value = failure(2)
        with self.assertLogs(level="WARNING"), self.assertRaisesRegex(quota.SourceError, "Timed out"):
            quota._read_limits_with_retry(self.peer)
        self.assertEqual(len(self.sent()), 1)

    def test_auth_limits_protocol_and_other_failures_are_not_retried(self):
        for response in (
            failure(2, "401 unauthorized"), failure(2, "403 forbidden"), failure(2, "429 rate limited"),
            failure(2, "quota exhausted"), failure(2, "other server error"), failure(2, code=-32602),
            failure(2, SEND_FAILURE + " forbidden"), {"id": 2, "result": []},
        ):
            with self.subTest(response=response):
                self.peer.send_json.reset_mock()
                self.peer.receive_json.return_value = response
                with self.assertRaises(quota.SourceError):
                    quota._read_limits_with_retry(self.peer)
                self.timer.sleep.assert_not_called()
                self.assertEqual(len(self.sent()), 1)

    def test_original_body_fallback_and_real_monthly_window_are_preserved(self):
        self.peer.receive_json.return_value = failure(
            2, 'upstream body={"rateLimits":{"primary":{"windowDurationMins":43200}}}',
        )
        payload = quota._read_limits_with_retry(self.peer)
        self.assertEqual(payload["rateLimits"]["primary"]["windowDurationMins"], 43200)
        self.assertIsNone(quota.choose_weekly_window(payload)[0])
        self.timer.sleep.assert_not_called()

    def test_initialization_and_broken_pipes_are_not_retried(self):
        self.peer.receive_json.return_value = failure(1)
        with self.assertRaises(quota.SourceError):
            quota.jsonrpc_call(self.peer, 1, "initialize")
        self.peer.receive_json.side_effect = quota.SourceError("Codex app-server output closed")
        with self.assertRaises(quota.SourceError):
            quota._read_limits_with_retry(self.peer)
        self.assertEqual(self.sent(), [(1, "initialize"), (2, "account/rateLimits/read")])
        self.timer.sleep.assert_not_called()
