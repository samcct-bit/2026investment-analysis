"""離線測試：不呼叫 LINE、行情服務或真實持股，全部使用虛構資料。"""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import briefing_delivery as delivery

TZ = ZoneInfo("Asia/Taipei")


def at(hour: int, minute: int, day: int = 4) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=TZ)


class FakeLine:
    """模擬 LINE 24 小時的已受理 retry key（測試日期不跨 24h）。"""
    def __init__(self):
        self.accepted = {}
        self.attempts = []

    def __call__(self, token, user_id, message, key):
        self.attempts.append((message, key))
        if key in self.accepted:
            return 409, True
        self.accepted[key] = message
        return 200, False


class DeliveryTests(unittest.TestCase):
    def run_at(self, now, post, build=Mock(return_value="test briefing"), **kwargs):
        return delivery.run_delivery(
            token="fake-test-token", user_id="test-user-1",
            build_message=build,
            now_fn=lambda: now,
            post=post, sleep=lambda _: None, **kwargs,
        )

    def test_only_weekdays_and_no_early_send(self):
        post = Mock()
        build = Mock()
        self.assertEqual(self.run_at(at(8, 29), post, build), (True, "SKIP_EARLY"))
        self.assertEqual(self.run_at(at(8, 30, 3), post, build), (True, "SKIP_WEEKEND"))
        post.assert_not_called()
        build.assert_not_called()

    def test_primary_and_backups_only_one_accepted(self):
        server = FakeLine()
        self.assertEqual(self.run_at(at(8, 30), server), (True, "LINE_ACCEPTED_BRIEFING"))
        for hour, minute in [(8, 35), (8, 45), (8, 55), (9, 5), (15, 6)]:
            self.assertEqual(self.run_at(at(hour, minute), server), (True, "LINE_ALREADY_ACCEPTED_TODAY"))
        self.assertEqual(len(server.accepted), 1)
        self.assertEqual(len({key for _, key in server.attempts}), 1)
        self.assertEqual(next(iter(server.accepted.values())), "test briefing")

    def test_backup_after_build_failure(self):
        server = FakeLine()
        invalid = Mock(side_effect=RuntimeError("secret example not included in output"))
        self.assertEqual(self.run_at(at(8, 30), server, invalid), (False, "FAILED_BRIEFING_GENERATION"))
        self.assertEqual(len(server.accepted), 0)
        self.assertEqual(self.run_at(at(8, 35), server), (True, "LINE_ACCEPTED_BRIEFING"))

    def test_late_notice_once_no_generation(self):
        server = FakeLine()
        build = Mock()
        self.assertEqual(self.run_at(at(9, 5), server, build), (True, "LINE_ACCEPTED_LATE_NOTICE"))
        self.assertEqual(self.run_at(at(15, 6), server, build), (True, "LINE_ALREADY_ACCEPTED_TODAY"))
        build.assert_not_called()
        self.assertIn("停止補送盤前分析", next(iter(server.accepted.values())))
        self.assertEqual(len(server.accepted), 1)

    def test_timeout_after_server_accepts_then_retry_no_duplicate(self):
        server = FakeLine()
        calls = []
        def lost_response(token, user, message, key):
            calls.append(key)
            status = server(token, user, message, key)
            return (0, False) if len(calls) == 1 else status
        self.assertEqual(self.run_at(at(8, 30), lost_response), (True, "LINE_ALREADY_ACCEPTED_TODAY"))
        self.assertEqual(len(set(calls)), 1)
        self.assertEqual(len(server.accepted), 1)

    def test_http_409_without_acceptance_is_failure(self):
        self.assertEqual(self.run_at(at(8, 30), Mock(return_value=(409, False))), (False, "FAILED_LINE_HTTP_409"))

    def test_retryable_http_failures(self):
        post = Mock(side_effect=[(503, False), (429, False), (200, False)])
        self.assertEqual(self.run_at(at(8, 30), post), (True, "LINE_ACCEPTED_BRIEFING"))
        self.assertEqual(len({call.args[3] for call in post.call_args_list}), 1)
        post = Mock(return_value=(503, False))
        self.assertEqual(self.run_at(at(8, 30), post), (False, "FAILED_LINE_TRANSIENT_RETRY_EXHAUSTED"))
        self.assertEqual(post.call_count, 3)

    def test_cross_open_before_send_uses_late_notice(self):
        server = FakeLine()
        now = Mock(side_effect=[at(8, 59), at(9, 0)])
        result = delivery.run_delivery(token="fake", user_id="test-user-1",
            build_message=lambda:"never send stale analysis", now_fn=now, post=server, sleep=lambda _:None)
        self.assertEqual(result, (True, "LINE_ACCEPTED_LATE_NOTICE"))
        self.assertNotIn("never send", next(iter(server.accepted.values())))

    def test_cross_day_skips_stale_run(self):
        post = Mock()
        self.assertEqual(self.run_at(at(8, 30), post, expected_day=date(2027, 1, 1)), (True, "SKIPPED_STALE_RUN_DATE"))
        post.assert_not_called()

    def test_different_day_or_recipient_has_different_key(self):
        day = date(2027, 1, 4)
        self.assertEqual(delivery.daily_retry_key(day, "test-user-1"), delivery.daily_retry_key(day, "test-user-1"))
        self.assertNotEqual(delivery.daily_retry_key(day, "test-user-1"), delivery.daily_retry_key(day, "test-user-2"))
        self.assertNotEqual(delivery.daily_retry_key(day, "test-user-1"), delivery.daily_retry_key(date(2027, 1, 5), "test-user-1"))

    def test_missing_configuration_fails_closed(self):
        build = Mock()
        post = Mock()
        result = delivery.run_delivery(token="", user_id="test-user-1", build_message=build,
            now_fn=lambda:at(8, 30), post=post)
        self.assertEqual(result, (False, "FAILED_MISSING_LINE_CONFIGURATION"))
        post.assert_not_called()
        build.assert_not_called()

    def test_transport_reuses_retry_header_and_detects_409(self):
        key = delivery.daily_retry_key(date(2027, 1, 4), "test-user-1")
        with patch.object(delivery, "urlopen", side_effect=HTTPError(delivery.LINE_PUSH_URL,409,"Conflict",{"x-line-accepted-request-id":"fake-id"},None)) as opened:
            self.assertEqual(delivery._post_line("fake-token", "test-user-1", "test", key), (409, True))
            request=opened.call_args.args[0]
            self.assertEqual(request.get_header("X-line-retry-key"),key)
        with patch.object(delivery, "urlopen", side_effect=URLError("test")):
            self.assertEqual(delivery._post_line("fake-token","test-user-1","test",key),(0,False))


if __name__ == "__main__":
    unittest.main()
