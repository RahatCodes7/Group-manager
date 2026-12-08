"""Owner identity (bug: owner rights could be hijacked via a recycled @username).

Telegram usernames can be released and re-registered by somebody else. With
username-only matching, whoever grabbed the handle inherited owner rights.
`is_owner()` now prefers the numeric OWNER_ID; when an ID is configured, a
bare username can no longer prove ownership.

These tests need a database for the config lookup; they skip without one.
"""
import os
import unittest

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class OwnerIdentityTests(unittest.TestCase):
    def setUp(self):
        from database import db
        self.db = db
        db.update_config("owner_username", "realowner")
        db.update_config("owner_id", "")
        os.environ.pop("OWNER_ID", None)

    def tearDown(self):
        os.environ.pop("OWNER_ID", None)

    def test_legacy_username_mode(self):
        from bot_handlers import is_owner
        self.assertTrue(is_owner("realowner"))
        self.assertTrue(is_owner("@realowner"))
        self.assertFalse(is_owner("someoneelse"))

    def test_id_mode_blocks_username_hijack(self):
        from bot_handlers import is_owner
        os.environ["OWNER_ID"] = "111111"
        self.assertTrue(is_owner("realowner", 111111), "real owner rejected by id")
        self.assertFalse(is_owner("realowner", 999999),
                         "attacker who took the handle was treated as owner")
        self.assertFalse(is_owner("realowner"),
                         "bare username satisfied ID mode")

    def test_owner_id_from_db_config(self):
        from bot_handlers import is_owner
        self.db.update_config("owner_id", "222222")
        self.assertTrue(is_owner(None, 222222))
        self.assertFalse(is_owner("realowner", 111111))


if __name__ == "__main__":
    unittest.main()
