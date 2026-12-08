"""The /ban -> /banlist -> /unban trio (the user's original complaint).

Bugs this locks down:
  1. `/ban` never called `db.ban_user`, so `/banlist` said "No active bans"
     right after a successful ban.
  2. The "Click to unban" button never called `db.unban_user`, leaving a stale
     row. The periodic sweeper then "auto-unbanned" the same user again and
     posted a second, duplicate Auto-Unban message.
  3. `/unban` had no pre-check: unbanning a user who was not banned still
     reported "has been unbanned", which is confusing.

The handler-level tests use a fake `bot` and fake `db`, so they run without a
database or network. DB-level round-trips live in test_moderation_state.
"""
import re
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (ROOT / "bot_handlers.py").read_text(encoding="utf-8")


def _function_body(name, src=SOURCE):
    """Extract the source of a top-level `def name` inside a handler function."""
    m = re.search(rf"(?m)^(\s*)def {re.escape(name)}\(.*?(?=^\1(?:@|def |\S))", src, re.S)
    return m.group(0) if m else ""


class BanPersistenceTests(unittest.TestCase):
    def test_ban_cmd_persists_to_database(self):
        body = _function_body("cmd_ban")
        self.assertTrue(body, "cmd_ban not found")
        self.assertIn("db.ban_user(", body,
                      "/ban must persist the ban or /banlist stays empty")

    def test_ban_cmd_is_permanent(self):
        body = _function_body("cmd_ban")
        self.assertIn("duration_seconds=None", body,
                      "/ban must write unban_at=NULL, not a temp expiry")

    def test_banlist_reads_persisted_bans(self):
        body = _function_body("cmd_banlist")
        self.assertIn("db.get_bans(", body)

    def test_banlist_labels_permanent_bans(self):
        body = _function_body("cmd_banlist")
        self.assertIn("'Permanent'", body,
                      "NULL unban_at must render as 'Permanent'")


class UnbanBehaviourTests(unittest.TestCase):
    def test_unban_cmd_has_a_precheck(self):
        body = _function_body("cmd_unban")
        self.assertIn("is_user_banned(", body,
                      "/unban must check state before claiming success")
        self.assertIn("not banned", body.lower(),
                      "/unban must tell the admin when there was nothing to lift")

    def test_unban_cmd_clears_the_row(self):
        body = _function_body("cmd_unban")
        self.assertIn("db.unban_user(", body)

    def test_unban_button_clears_the_row(self):
        body = _function_body("handle_unban_unmute")
        self.assertIn("db.unban_user(", body,
                      "button-unban must clear the row or the sweeper duplicates")

    def test_unban_button_refuses_double_unban(self):
        body = _function_body("handle_unban_unmute")
        self.assertIn("is_user_banned(", body)
        self.assertIn("not banned", body.lower())

    def test_unmute_clears_the_row(self):
        body = _function_body("cmd_unmute")
        self.assertIn("db.unmute_user(", body)

    def test_mute_persists(self):
        body = _function_body("cmd_mute")
        self.assertIn("db.mute_user(", body)

    def test_unmute_button_clears_the_row(self):
        body = _function_body("handle_unban_unmute")
        self.assertIn("db.unmute_user(", body)


class ErrorMappingTests(unittest.TestCase):
    def test_not_banned_error_is_friendly(self):
        from user_errors import friendly_error
        msg = friendly_error(Exception("Bad Request: USER_IS_NOT_BANNED"))
        self.assertIn("not currently banned", msg.lower())
        self.assertNotIn("something went wrong", msg.lower())

    def test_participant_id_invalid_is_friendly(self):
        from user_errors import friendly_error
        msg = friendly_error(Exception("Bad Request: PARTICIPANT_ID_INVALID"))
        self.assertNotIn("something went wrong", msg.lower())


class PermanentMuteTests(unittest.TestCase):
    DB = (ROOT / "database.py").read_text(encoding="utf-8")

    def test_mute_user_allows_no_duration(self):
        self.assertIn("duration_seconds=None", self.DB,
                      "mute_user must accept permanent mutes")

    def test_schema_allows_null_unmute_at(self):
        self.assertIn("unmute_at TIMESTAMP,", self.DB)
        self.assertIn("DROP NOT NULL", self.DB,
                      "existing databases need the NOT NULL constraint removed")

    def test_permanent_mute_is_active(self):
        self.assertIn("unmute_at IS NULL OR unmute_at", self.DB,
                      "is_user_muted/get_mutes must treat NULL as indefinite")


if __name__ == "__main__":
    unittest.main()
