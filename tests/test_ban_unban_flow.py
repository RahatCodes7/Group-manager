"""Behavioral /ban -> /banlist -> /unban flow tests (user's original complaint).

Bugs this locks down:
  1. `/ban` never called `db.ban_user`, so `/banlist` said "No active bans"
     right after a successful ban.
  2. The "Click to unban" button never called `db.unban_user`, leaving a stale
     row. The periodic sweeper then "auto-unbanned" the same user again and
     posted a second, duplicate Auto-Unban message.
  3. `/unban` had no pre-check: unbanning a user who was not banned still
     reported "has been unbanned".

These invoke the REAL handler functions (captured from register_handlers)
against FakeBot/FakeDB — no source-substring assertions. DB-level round
trips (permanent rows, NULL unban_at semantics) live in test_moderation_state.
"""
import unittest
from unittest.mock import patch

import bot_handlers
from user_errors import friendly_error

try:
    from tests.fake_telegram import FakeBot, FakeDB, make_callback, make_message, make_user, reply_to
except ImportError:
    from fake_telegram import FakeBot, FakeDB, make_callback, make_message, make_user, reply_to

ADMIN = make_user(999, "Admin", "admin")
TARGET = make_user(555, "Bad", "bad")
CHAT_ID = -1001


class _HandlerTestBase(unittest.TestCase):
    def setUp(self):
        self.fakedb = FakeDB()
        self.bot = FakeBot(admin_ids={ADMIN.id})
        bot_handlers.register_handlers(self.bot)
        patcher = patch.object(bot_handlers, "db", self.fakedb)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _admin_reply_msg(self, text, target=TARGET):
        return make_message(text, from_user=ADMIN, reply_to=reply_to(target))

    def _replies(self):
        return [text for (_, _, text, _) in self.bot.sent]


class BanFlowTests(_HandlerTestBase):
    def test_ban_persists_permanent_row(self):
        handler = self.bot.find_command_handler("ban")
        handler(self._admin_reply_msg("/ban spamming"))
        self.assertEqual(len(self.bot.calls("ban_chat_member")), 1)
        calls = self.fakedb.called("ban_user")
        self.assertEqual(len(calls), 1, "/ban must persist via db.ban_user")
        _, args, kwargs = calls[0]
        self.assertEqual(str(args[1]), "555")
        self.assertIsNone(kwargs.get("duration_seconds"),
                          "/ban must be permanent (unban_at NULL)")
        self.assertTrue(self.fakedb.is_user_banned(CHAT_ID, 555))
        self.assertTrue(any("banned" in t.lower() for t in self._replies()))

    def test_mute_persists_permanent_row(self):
        handler = self.bot.find_command_handler("mute")
        handler(self._admin_reply_msg("/mute"))
        self.assertEqual(len(self.bot.calls("restrict_chat_member")), 1)
        calls = self.fakedb.called("mute_user")
        self.assertEqual(len(calls), 1, "/mute must persist via db.mute_user")
        self.assertIsNone(calls[0][2].get("duration_seconds"))
        self.assertTrue(self.fakedb.is_user_muted(CHAT_ID, 555))

    def test_banlist_shows_persisted_permanent_ban(self):
        self.fakedb.ban_user(CHAT_ID, 555, duration_seconds=None, reason="spam")
        self.fakedb.users[555] = {"first_name": "Bad"}
        handler = self.bot.find_command_handler("banlist")
        handler(make_message("/banlist", from_user=ADMIN))
        text = " ".join(self._replies())
        self.assertIn("555", text)
        self.assertIn("Permanent", text, "NULL unban_at must render as Permanent")
        self.assertIn("spam", text)


class UnbanFlowTests(_HandlerTestBase):
    def test_unban_when_not_banned_is_honest(self):
        handler = self.bot.find_command_handler("unban")
        handler(self._admin_reply_msg("/unban"))  # target status: member
        text = " ".join(self._replies()).lower()
        self.assertIn("not banned", text)
        self.assertNotIn("has been unbanned", text)
        for _, _, kw in self.bot.calls("unban_chat_member"):
            self.assertTrue(kw.get("only_if_banned"),
                            "nothing-to-lift path must use only_if_banned=True")

    def test_unban_clears_persisted_row(self):
        self.fakedb.ban_user(CHAT_ID, 555, duration_seconds=None, reason="spam")
        self.bot.status_by_user[555] = "kicked"  # Telegram still shows banned state
        handler = self.bot.find_command_handler("unban")
        handler(self._admin_reply_msg("/unban"))
        self.assertFalse(self.fakedb.is_user_banned(CHAT_ID, 555),
                         "row must be cleared or the sweeper duplicates the unban")
        self.assertEqual(len(self.bot.calls("unban_chat_member")), 1)
        self.assertTrue(any("unbanned" in t.lower() for t in self._replies()))

    def test_unban_button_clears_row_and_second_click_is_noop(self):
        """Regression: button-unban must clear the row; a second click must
        not re-report success (and must not re-fire the Telegram unban)."""
        self.fakedb.ban_user(CHAT_ID, 555, duration_seconds=None, reason="spam")
        self.bot.status_by_user[555] = "kicked"
        handler = self.bot.find_callback_handler("unban_555")

        handler(make_callback("unban_555"))
        self.assertFalse(self.fakedb.is_user_banned(CHAT_ID, 555))
        self.assertEqual(len(self.bot.calls("unban_chat_member")), 1)
        answers = [c[1][1] for c in self.bot.calls("answer_callback_query")]
        self.assertTrue(any("unbanned" in a.lower() for a in answers))

        # Second click: user no longer banned anywhere.
        self.bot.status_by_user[555] = "member"
        handler(make_callback("unban_555", call_id="cb2"))
        self.assertEqual(len(self.bot.calls("unban_chat_member")), 1,
                         "second click re-fired the Telegram unban")
        answers = [c[1][1] for c in self.bot.calls("answer_callback_query")]
        self.assertTrue(any("not banned" in a.lower() for a in answers),
                        f"second click should honestly say not banned: {answers}")

    def test_unmute_button_clears_row(self):
        self.fakedb.mute_user(CHAT_ID, 555, duration_seconds=3600, reason="spam")
        handler = self.bot.find_callback_handler("unmute_555")
        handler(make_callback("unmute_555"))
        self.assertFalse(self.fakedb.is_user_muted(CHAT_ID, 555))
        self.assertEqual(len(self.bot.calls("restrict_chat_member")), 1)


class ErrorMappingTests(unittest.TestCase):
    def test_not_banned_error_is_friendly(self):
        msg = friendly_error(Exception("Bad Request: USER_IS_NOT_BANNED"))
        self.assertIn("not currently banned", msg.lower())
        self.assertNotIn("something went wrong", msg.lower())

    def test_participant_id_invalid_is_friendly(self):
        msg = friendly_error(Exception("Bad Request: PARTICIPANT_ID_INVALID"))
        self.assertNotIn("something went wrong", msg.lower())


if __name__ == "__main__":
    unittest.main()
