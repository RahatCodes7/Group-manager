"""Behavioral warning-scope tests (bug: cross-group warning wipe).

`warn_reset_user(user_id)` deactivates warnings for the user in EVERY chat;
`warn_reset_chat(chat_id, user_id)` deactivates them for one chat only.
Group-scoped flows must use the latter:

  * the warn-limit punishment (_warn_punishment)
  * /resetwarn, /clearwarn, /resetwarnings   (cmd_removewarn)
  * the dashboard remote "warn" action when the limit is reached

Otherwise a punishment in group A silently erases warnings earned in B and C.
The global reset stays available ONLY via the dashboard's explicit
/api/reset_warnings endpoint (user-initiated, all groups).

Handler-level tests invoke the real functions against FakeBot/FakeDB; the
dashboard test exercises the real endpoint against PostgreSQL (DB-gated).
"""
import os
import unittest
from unittest.mock import patch

import bot_handlers

try:
    from tests.fake_telegram import FakeBot, FakeDB, make_message, make_user, reply_to
except ImportError:
    from fake_telegram import FakeBot, FakeDB, make_message, make_user, reply_to

ADMIN = make_user(999, "Admin", "admin")
TARGET = make_user(555, "Bad", "bad")
CHAT_A, CHAT_B = -1001, -2002


class WarningScopeHandlerTests(unittest.TestCase):
    def setUp(self):
        self.fakedb = FakeDB()
        self.fakedb.warnings[(str(CHAT_A), "555")] = 3
        self.fakedb.warnings[(str(CHAT_B), "555")] = 2
        self.bot = FakeBot(admin_ids={ADMIN.id})
        bot_handlers.register_handlers(self.bot)
        patcher = patch.object(bot_handlers, "db", self.fakedb)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_warn_punishment_resets_only_that_chat(self):
        msg = make_message("", from_user=TARGET)
        applied = bot_handlers._warn_punishment(
            self.bot, msg, CHAT_A, 555, "Bad", "ban", "spam", 3)
        self.assertTrue(applied)
        self.assertEqual(self.fakedb.warnings[(str(CHAT_A), "555")], 0)
        self.assertEqual(self.fakedb.warnings[(str(CHAT_B), "555")], 2,
                         "punishment in A wiped warnings earned in B")
        self.assertEqual(self.fakedb.called("warn_reset_user"), [],
                         "global reset used by a group-scoped punishment")
        self.assertEqual(len(self.bot.calls("ban_chat_member")), 1)

    def test_warn_punishment_tban_also_chat_scoped(self):
        msg = make_message("", from_user=TARGET)
        applied = bot_handlers._warn_punishment(
            self.bot, msg, CHAT_A, 555, "Bad", "tban 1d", "spam", 3)
        self.assertTrue(applied)
        self.assertEqual(self.fakedb.warnings[(str(CHAT_B), "555")], 2)
        self.assertEqual(self.fakedb.called("warn_reset_user"), [])
        self.assertTrue(self.fakedb.is_user_banned(CHAT_A, 555))

    def test_resetwarn_command_is_chat_scoped(self):
        handler = self.bot.find_command_handler("resetwarn")
        msg = make_message("/resetwarn", from_user=ADMIN, reply_to=reply_to(TARGET))
        handler(msg)
        self.assertEqual(self.fakedb.warnings[(str(CHAT_A), "555")], 0)
        self.assertEqual(self.fakedb.warnings[(str(CHAT_B), "555")], 2)
        self.assertEqual(self.fakedb.called("warn_reset_user"), [])
        resets = self.fakedb.called("warn_reset_chat")
        self.assertEqual(len(resets), 1)
        self.assertEqual(str(resets[0][1][0]), str(CHAT_A))

    def test_removewarn_removes_one_without_reset(self):
        handler = self.bot.find_command_handler("removewarn")
        msg = make_message("/removewarn", from_user=ADMIN, reply_to=reply_to(TARGET))
        handler(msg)
        self.assertEqual(self.fakedb.warnings[(str(CHAT_A), "555")], 2)
        self.assertEqual(self.fakedb.called("warn_reset_chat"), [])
        self.assertEqual(self.fakedb.called("warn_reset_user"), [])


@unittest.skipUnless(bool(os.environ.get("DATABASE_URL", "").strip()),
                     "DATABASE_URL not set — PostgreSQL integration test")
class DashboardRemoteWarnScopeTests(unittest.TestCase):
    USER = 880123801
    GROUP_A = -100880123801
    GROUP_B = -100880123802

    @classmethod
    def setUpClass(cls):
        from database import db
        cls.db = db
        cls._cleanup()
        db.ensure_user(cls.USER, name="Scope Probe")
        db.ensure_group(cls.GROUP_A, name="Scope A")
        db.ensure_group(cls.GROUP_B, name="Scope B")
        for _ in range(2):
            db.warn_add(cls.GROUP_B, cls.USER, "seeded", None, 0, "Scope Probe")

    @classmethod
    def _cleanup(cls):
        cls.db.warn_reset_user(cls.USER)
        cls.db.delete_user(str(cls.USER))
        cls.db.delete_group(str(cls.GROUP_A))
        cls.db.delete_group(str(cls.GROUP_B))

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()
        os.environ.pop("ADMIN_PASSWORD", None)

    def _client(self):
        import importlib
        os.environ["ADMIN_PASSWORD"] = ""
        import app as appmod
        importlib.reload(appmod)
        try:
            from fastapi.testclient import TestClient
        except Exception:
            self.skipTest("starlette TestClient (httpx) not installed")
        self._prev_bot = appmod.bot_manager.bot
        appmod.bot_manager.bot = FakeBot()  # endpoint requires a running bot
        self.addCleanup(setattr, appmod.bot_manager, "bot", self._prev_bot)
        return TestClient(appmod.app, follow_redirects=False)

    def test_remote_warn_punishment_clears_only_that_group(self):
        c = self._client()
        # Default limit is 3: three warns in A trigger ban+scoped reset.
        for i in range(3):
            r = c.post("/api/remote_action", data={
                "group_id": str(self.GROUP_A), "user_id": str(self.USER),
                "action": "warn"})
            self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(len(self.db.warn_list(self.GROUP_A, self.USER)), 0,
                         "group A warnings should be reset after punishment")
        self.assertEqual(len(self.db.warn_list(self.GROUP_B, self.USER)), 2,
                         "dashboard punishment in A wiped group B history")

        # The explicit global reset endpoint DOES clear every group
        # (form endpoint: success is a 303 redirect to /?success=...).
        r = c.post("/api/reset_warnings", data={"user_id": str(self.USER)})
        self.assertEqual(r.status_code, 303, r.text[:300])
        self.assertIn("success=WarningsReset", r.headers.get("location", ""))
        self.assertEqual(len(self.db.warn_list(self.GROUP_B, self.USER)), 0)


if __name__ == "__main__":
    unittest.main()
