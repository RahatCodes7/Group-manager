"""Clock consistency regressions.

- CAPTCHA scheduler compared a naive `datetime.utcnow()` against DB
  join_time strings; join_time now comes from an app-side UTC write
  (add_pending_captcha) and is parsed as aware UTC — the pairing is
  tested end-to-end through the real scheduler sweep.
- groups.last_active was written with server-LOCAL naive now() while
  users/mutes/bans use UTC. A fake datetime class makes the choice
  observable even on UTC hosts (naive sentinel != aware sentinel).
- Welcome/goodbye {date} placeholders used server-local dates; they now
  use chat_activity.get_today() (configured timezone).
"""
import os
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import bot_handlers
import chat_activity

try:
    from tests.fake_telegram import FakeDB, FakeTeleBot
except ImportError:
    from fake_telegram import FakeDB, FakeTeleBot

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


class CaptchaClockTests(unittest.TestCase):
    """Drive the real BotManager scheduler with aged/fresh captchas."""

    def setUp(self):
        import bot_manager as bm
        import tictactoe
        self.bm = bm
        FakeTeleBot.instances.clear()
        self.fakedb = FakeDB()
        self.fakedb.config = {"bot_token": "test-token", "is_running": True}
        self.fakedb.group = {"captcha_kick": 1, "captcha_kick_time": "1h",
                             "captcha_mute_time": ""}
        now_utc = datetime.now(timezone.utc)
        aged = (now_utc - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        fresh = now_utc.strftime("%Y-%m-%d %H:%M:%S")
        self.fakedb.pending_captchas = [
            {"chat_id": "-1001", "user_id": "555", "join_time": aged},
            {"chat_id": "-1001", "user_id": "777", "join_time": fresh},
        ]
        self.manager = bm.BotManager()
        self._patches = [
            patch.object(bm, "db", self.fakedb),
            patch.object(bm.telebot, "TeleBot", FakeTeleBot),
            patch.object(tictactoe, "init_db", lambda: None),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(self._teardown)

    def _teardown(self):
        try:
            self.manager.stop_bot()
        finally:
            for p in reversed(self._patches):
                p.stop()

    def test_aged_captcha_kicked_fresh_captcha_left_alone(self):
        self.assertTrue(self.manager.start_bot())
        deadline = time.time() + 8
        bot = None
        while time.time() < deadline:
            if FakeTeleBot.instances:
                bot = FakeTeleBot.instances[0]
                if bot.calls("ban_chat_member"):
                    break
            time.sleep(0.05)
        self.assertIsNotNone(bot, "bot never started")
        bans = bot.calls("ban_chat_member")
        self.assertEqual(len(bans), 1, f"expected exactly the aged captcha kick: {bans}")
        self.assertEqual(bans[0][1][1], 555)
        self.assertEqual(len(bot.calls("unban_chat_member")), 1,
                         "kick must ban then unban")
        removed = self.fakedb.called("remove_pending_captcha")
        self.assertEqual(len(removed), 1)
        self.assertEqual(str(removed[0][1][1]), "555")


class _FakeDT(datetime):
    """datetime.now() (naive) returns a 2000 sentinel; now(tz) a 2030 one.

    If any code path regresses to naive local now(), the stored string
    becomes the 2000 sentinel and the DB assertions fail — even on a UTC host.
    """

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return datetime(2000, 1, 1, 0, 0, 0)
        return datetime(2030, 5, 4, 3, 2, 1, tzinfo=tz)


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class UtcWriteClockTests(unittest.TestCase):
    CHAT = "-100880777003"
    USER = "880777003"

    @classmethod
    def setUpClass(cls):
        from database import db
        cls.db = db
        cls._cleanup()

    @classmethod
    def _cleanup(cls):
        with cls.db.lock:
            c = cls.db.conn.cursor()
            c.execute("DELETE FROM pending_captchas WHERE chat_id=%s", (cls.CHAT,))
            cls.db.conn.commit()
        cls.db.delete_group(cls.CHAT)
        cls.db.delete_user(cls.USER)

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    def test_add_message_count_writes_utc(self):
        import database as dbmod
        self.db.ensure_group(int(self.CHAT), name="Clock Room")
        with patch.object(dbmod, "datetime", _FakeDT):
            self.db.add_message_count(self.CHAT)
        with self.db.lock:
            c = self.db.conn.cursor()
            c.execute("SELECT last_active FROM groups WHERE chat_id=%s", (self.CHAT,))
            row = c.fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["last_active"].strftime("%Y-%m-%d %H:%M:%S"),
                         "2030-05-04 03:02:01",
                         "last_active written with naive local time, not UTC")

    def test_add_pending_captcha_stores_app_utc_join_time(self):
        import database as dbmod
        with patch.object(dbmod, "datetime", _FakeDT):
            self.db.add_pending_captcha(self.CHAT, self.USER, "button", "42")
        with self.db.lock:
            c = self.db.conn.cursor()
            c.execute("SELECT join_time FROM pending_captchas WHERE chat_id=%s AND user_id=%s",
                      (self.CHAT, self.USER))
            row = c.fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(str(row["join_time"])[:19], "2030-05-04 03:02:01",
                         "join_time must be app-side UTC (scheduler compares aware UTC)")


class WelcomeDateTimezoneTests(unittest.TestCase):
    def test_handlers_use_configured_today(self):
        self.assertIs(bot_handlers.get_today, chat_activity.get_today)


if __name__ == "__main__":
    unittest.main()
