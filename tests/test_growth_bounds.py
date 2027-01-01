"""Growth-bound regressions: event-log retention + LIKE wildcard escaping.

- The dashboard `logs` table was insert-only forever. log_event now runs a
  daily retention sweep (LOG_RETENTION_DAYS, default 30, 0 = keep forever).
- search_items interpolated the raw query into LIKE patterns, so `%`/`_`
  in user input acted as wildcards (searching "%" dumped the whole table).

DB-gated: skips without DATABASE_URL.
"""
import os
import unittest

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())
_OLD_EVENT = "__retention_probe_old__"
_FRESH_EVENT = "__retention_probe_fresh__"
_LIKE_USER_A = 880123781
_LIKE_USER_B = 880123782


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class GrowthBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from database import db
        cls.db = db

    @classmethod
    def tearDownClass(cls):
        cls.db.delete_user(str(_LIKE_USER_A))
        cls.db.delete_user(str(_LIKE_USER_B))
        os.environ.pop("LOG_RETENTION_DAYS", None)
        cls._cleanup_logs()

    @classmethod
    def _cleanup_logs(cls):
        with cls.db.lock:
            c = cls.db.conn.cursor()
            c.execute("DELETE FROM logs WHERE event IN (%s, %s)",
                      (_OLD_EVENT, _FRESH_EVENT))
            cls.db.conn.commit()

    def _seed_log(self, event, days_ago):
        with self.db.lock:
            c = self.db.conn.cursor()
            c.execute(
                "INSERT INTO logs (event, timestamp) "
                "VALUES (%s, now() - make_interval(days => %s))",
                (event, days_ago))
            self.db.conn.commit()

    def _log_events(self):
        with self.db.lock:
            c = self.db.conn.cursor()
            c.execute("SELECT event FROM logs WHERE event IN (%s, %s)",
                      (_OLD_EVENT, _FRESH_EVENT))
            return {r["event"] for r in c.fetchall()}

    def test_log_retention_prunes_old_rows(self):
        os.environ["LOG_RETENTION_DAYS"] = "30"
        self.db._last_log_prune = 0.0
        self._seed_log(_OLD_EVENT, 40)
        self._seed_log(_FRESH_EVENT, 1)
        try:
            self.db.log_event("__retention_trigger__")
            events = self._log_events()
            self.assertNotIn(_OLD_EVENT, events, "40-day-old log row survived pruning")
            self.assertIn(_FRESH_EVENT, events, "fresh log row was pruned")
        finally:
            self._cleanup_logs()
            with self.db.lock:
                c = self.db.conn.cursor()
                c.execute("DELETE FROM logs WHERE event = '__retention_trigger__'")
                self.db.conn.commit()

    def test_log_retention_disabled_at_zero(self):
        os.environ["LOG_RETENTION_DAYS"] = "0"
        self.db._last_log_prune = 0.0
        self._seed_log(_OLD_EVENT, 400)
        try:
            self.db.log_event("__retention_trigger2__")
            self.assertIn(_OLD_EVENT, self._log_events(),
                          "retention=0 must keep everything")
        finally:
            self._cleanup_logs()
            with self.db.lock:
                c = self.db.conn.cursor()
                c.execute("DELETE FROM logs WHERE event = '__retention_trigger2__'")
                self.db.conn.commit()

    def test_search_items_escapes_like_wildcards(self):
        self.db.ensure_user(_LIKE_USER_A, name="100%_cool\\guy")
        self.db.ensure_user(_LIKE_USER_B, name="1000abc")
        try:
            users, _ = self.db.search_items("100%")
            self.assertIn(str(_LIKE_USER_A), users)
            self.assertNotIn(str(_LIKE_USER_B), users,
                             "'%' wildcard matched the non-literal row")

            users, _ = self.db.search_items("%")
            self.assertEqual(set(users) & {str(_LIKE_USER_A), str(_LIKE_USER_B)},
                             {str(_LIKE_USER_A)},
                             "bare '%' must match only literal-% rows")

            users, _ = self.db.search_items("100")
            self.assertIn(str(_LIKE_USER_A), users)
            self.assertIn(str(_LIKE_USER_B), users)

            users, groups = self.db.search_items("   ")
            self.assertEqual((users, groups), ({}, {}),
                             "blank query must not dump the tables")
        finally:
            self.db.delete_user(str(_LIKE_USER_A))
            self.db.delete_user(str(_LIKE_USER_B))


if __name__ == "__main__":
    unittest.main()
