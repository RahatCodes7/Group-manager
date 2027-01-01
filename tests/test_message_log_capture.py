"""Message-capture middleware coverage (message_log/capture.py).

log_message stores group/DM messages for the dashboard Messages viewer.
Tests drive it with fake telebot messages and a recording fake DB (no
Postgres needed): stored row shape, media labels, reply snippets, skips
(bots/channels/service events), text clipping, enable/disable env, and
the hourly-throttled retention prune.
"""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from message_log import capture

try:
    from tests.fake_telegram import FakeBot
except ImportError:
    from fake_telegram import FakeBot


class _RecorderDB:
    def __init__(self):
        self.saved = []
        self.prunes = []

    def save_chat_message(self, row):
        self.saved.append(row)
        return True

    def prune_chat_messages(self, days):
        self.prunes.append(days)
        return 0


def _user(**kw):
    base = dict(id=42, first_name="Ann", last_name="", username="ann", is_bot=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _chat(**kw):
    base = dict(id=-1001, type="supergroup", title="Room")
    base.update(kw)
    return SimpleNamespace(**base)


def _msg(**kw):
    base = dict(chat=_chat(), from_user=_user(), text="hello", caption=None,
                message_id=7, date=1798761600, content_type="text",
                reply_to_message=None)
    base.update(kw)
    return SimpleNamespace(**base)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.rec = _RecorderDB()
        patcher = patch.object(capture, "db", self.rec)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._prev_prune = capture._last_prune
        capture._last_prune = time.time()  # suppress prune unless a test opts in
        self.addCleanup(setattr, capture, "_last_prune", self._prev_prune)
        env = patch.dict(os.environ)
        env.start()
        os.environ.pop("MESSAGE_LOG_ENABLED", None)
        os.environ.pop("MESSAGE_LOG_RETENTION_DAYS", None)
        self.addCleanup(env.stop)

    def test_text_message_row_shape(self):
        capture.log_message(_msg())
        self.assertEqual(len(self.rec.saved), 1)
        row = self.rec.saved[0]
        self.assertEqual(row["chat_id"], "-1001")
        self.assertEqual(row["chat_type"], "supergroup")
        self.assertEqual(row["chat_title"], "Room")
        self.assertEqual(row["message_id"], 7)
        self.assertEqual(row["user_id"], "42")
        self.assertEqual(row["user_name"], "Ann")
        self.assertEqual(row["username"], "ann")
        self.assertEqual(row["content_type"], "text")
        self.assertEqual(row["text"], "hello")
        self.assertEqual(row["sent_at"], 1798761600)
        self.assertIsNone(row["reply_to_message_id"])

    def test_reply_snippet_captured(self):
        original = _msg(text="original text", message_id=6)
        capture.log_message(_msg(text="a reply", reply_to_message=original))
        row = self.rec.saved[0]
        self.assertEqual(row["reply_to_message_id"], 6)
        self.assertEqual(row["reply_to_user_name"], "Ann")
        self.assertEqual(row["reply_to_text"], "original text")

    def test_photo_with_caption_uses_label(self):
        capture.log_message(_msg(content_type="photo", text=None, caption="look"))
        row = self.rec.saved[0]
        self.assertEqual(row["content_type"], "photo")
        self.assertEqual(row["text"], "📷 Photo: look")

    def test_long_text_is_clipped(self):
        capture.log_message(_msg(text="x" * 5000))
        self.assertLessEqual(len(self.rec.saved[0]["text"]), capture.MAX_TEXT_CHARS)

    def test_bots_channels_and_service_events_skipped(self):
        capture.log_message(_msg(from_user=_user(is_bot=True)))
        capture.log_message(_msg(chat=_chat(type="channel")))
        capture.log_message(_msg(content_type="new_chat_members", text=None))
        capture.log_message(_msg(from_user=None))
        self.assertEqual(self.rec.saved, [])

    def test_disabled_via_env(self):
        os.environ["MESSAGE_LOG_ENABLED"] = "0"
        capture.log_message(_msg())
        self.assertEqual(self.rec.saved, [])

    def test_db_failure_never_raises(self):
        class Boom:
            def save_chat_message(self, row):
                raise RuntimeError("db down")

            def prune_chat_messages(self, days):
                raise RuntimeError("db down")

        capture.db = Boom()
        capture.log_message(_msg())  # must not raise

    def test_prune_runs_once_per_interval(self):
        capture._last_prune = 0.0
        capture.log_message(_msg())
        capture.log_message(_msg(message_id=8))
        self.assertEqual(self.rec.prunes, [30],
                         "prune must run once with the default 30d retention")

    def test_prune_retention_from_env(self):
        os.environ["MESSAGE_LOG_RETENTION_DAYS"] = "7"
        capture._last_prune = 0.0
        capture.log_message(_msg())
        self.assertEqual(self.rec.prunes, [7])

    def test_middleware_registration_captures_messages(self):
        bot = FakeBot()
        capture.register_message_log(bot)
        handler = bot.handlers[0]["func"]
        handler(bot, _msg(text="via middleware"))
        self.assertEqual(len(self.rec.saved), 1)
        self.assertEqual(self.rec.saved[0]["text"], "via middleware")


if __name__ == "__main__":
    unittest.main()
