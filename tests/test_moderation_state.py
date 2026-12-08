"""Ban / mute state consistency (bug: /banlist empty, stale rows re-fire).

`/tban` and warn-punishments write to `user_bans`/`user_mutes`; `/ban`, `/kick`,
`/mute` and `/unmute` historically did not, so:
  * /banlist showed nothing right after a /ban
  * a permanent ban was silently lifted when an older temp-ban row expired
  * unmuting left a phantom row in /mutelist and the dashboard

These are DB-level tests; they skip without a real DATABASE_URL.
"""
import os
import unittest

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class ModerationStateTests(unittest.TestCase):
    CHAT = "-1001234"
    USER = 5550001

    def setUp(self):
        from database import db
        self.db = db
        db.unban_user(self.CHAT, self.USER)
        db.unmute_user(self.CHAT, self.USER)

    def test_tban_then_unban_clears_the_row(self):
        db = self.db
        db.ban_user(self.CHAT, self.USER, duration_seconds=3600, reason="flood", banned_by="admin")
        self.assertTrue(db.is_user_banned(self.CHAT, self.USER))
        self.assertEqual(len(db.get_bans(self.CHAT)), 1, "/banlist should list it")

        db.unban_user(self.CHAT, self.USER)
        self.assertFalse(db.is_user_banned(self.CHAT, self.USER))
        self.assertEqual(db.get_bans(self.CHAT), [], "row must be deleted on unban")

    def test_permanent_ban_overwrites_expired_temp_ban(self):
        """A temp ban row must not resurrect a later permanent ban."""
        db = self.db
        db.ban_user(self.CHAT, self.USER, duration_seconds=1, reason="temp", banned_by="admin")
        # simulate the temp ban expiring
        c = db.conn.cursor()
        c.execute(
            "UPDATE user_bans SET unban_at = NOW() - INTERVAL '10 minutes' "
            "WHERE chat_id=%s AND user_id=%s",
            (str(self.CHAT), str(self.USER)),
        )
        db.conn.commit()

        # permanent ban should replace the row (unban_at NULL)
        db.ban_user(self.CHAT, self.USER, duration_seconds=None, reason="perm", banned_by="admin")
        row = db.get_bans(self.CHAT)[0]
        self.assertIsNone(row["unban_at"], "permanent ban kept the stale expiry")
        self.assertEqual(db.get_expired_bans(), [], "stale expired row would auto-unban a permanent ban")

    def test_mute_then_unmute_clears_the_row(self):
        db = self.db
        db.mute_user(self.CHAT, self.USER, 3600, reason="spam", muted_by="admin")
        self.assertTrue(db.is_user_muted(self.CHAT, self.USER))
        self.assertEqual(len(db.get_mutes(self.CHAT)), 1)

        db.unmute_user(self.CHAT, self.USER)
        self.assertFalse(db.is_user_muted(self.CHAT, self.USER))
        self.assertEqual(db.get_mutes(self.CHAT), [])


if __name__ == "__main__":
    unittest.main()
