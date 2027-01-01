"""Single-poller lease (one getUpdates consumer per bot token).

Regression: two instances sharing BOT_TOKEN fought over polling —
telebot's infinity_polling swallows 409s internally and retries every
few seconds (ERROR spam in the logs) while updates were stolen
unpredictably. BotManager now claims a DB lease before polling: a
second instance refuses to start with one clear log line, the
scheduler refreshes the lease every sweep, and a takeover stops
polling instead of conflicting.
"""
import os
import unittest
import uuid
from unittest.mock import patch

import bot_manager as bm
import tictactoe

try:
    from tests.fake_telegram import FakeDB, FakeTeleBot
except ImportError:
    from fake_telegram import FakeDB, FakeTeleBot

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


class SecondInstanceRefusalTests(unittest.TestCase):
    """Behavioral: two BotManagers, one shared (fake) DB lease."""

    def setUp(self):
        FakeTeleBot.instances.clear()
        self.fakedb = FakeDB()
        self.fakedb.config = {"bot_token": "test-token", "is_running": True}
        self._patches = [
            patch.object(bm, "db", self.fakedb),
            patch.object(bm.telebot, "TeleBot", FakeTeleBot),
            patch.object(tictactoe, "init_db", lambda: None),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(self._teardown)
        self.managers = []

    def _teardown(self):
        for m in self.managers:
            try:
                m.stop_bot()
            except Exception:
                pass
        for p in reversed(self._patches):
            p.stop()

    def _manager(self):
        m = bm.BotManager()
        self.managers.append(m)
        return m

    def test_second_instance_refuses_to_poll(self):
        first = self._manager()
        self.assertTrue(first.start_bot())
        self.assertEqual(len(FakeTeleBot.instances), 1)

        second = self._manager()
        self.assertFalse(second.start_bot(),
                         "second instance must refuse while the lease is held")
        self.assertEqual(len(FakeTeleBot.instances), 1,
                         "refused instance must not even create a TeleBot")
        self.assertTrue(any("start refused" in line for line in self.fakedb.logs),
                        f"refusal should be logged for the dashboard: {self.fakedb.logs}")

    def test_restart_by_same_instance_reacquires(self):
        first = self._manager()
        self.assertTrue(first.start_bot())
        self.assertTrue(first.stop_bot())
        # Same manager restarting (dashboard toggle) keeps its identity
        # and re-acquires the lease immediately.
        self.assertTrue(first.start_bot())


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class BotLeaseDbTests(unittest.TestCase):
    """Real-DB lease semantics: exclude, refresh, steal-after-stale."""

    def setUp(self):
        from database import db
        self.db = db
        tag = uuid.uuid4().hex[:8]
        self.a, self.b = f"lease-a-{tag}", f"lease-b-{tag}"
        self._seed_stale("seed")

    def _seed_stale(self, owner):
        with self.db.lock:
            c = self.db.conn.cursor()
            c.execute("""CREATE TABLE IF NOT EXISTS bot_polling_lease (
                id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL,
                heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
            c.execute(
                """INSERT INTO bot_polling_lease (id, instance_id, heartbeat_at)
                   VALUES (1, %s, now() - interval '1 hour')
                   ON CONFLICT (id) DO UPDATE
                     SET instance_id = EXCLUDED.instance_id,
                         heartbeat_at = EXCLUDED.heartbeat_at""", (owner,))
            self.db.conn.commit()

    def tearDown(self):
        self._seed_stale("seed")

    def test_acquire_excludes_refresh_and_steal_after_stale(self):
        self.assertTrue(self.db.acquire_bot_lease(instance_id=self.a))
        self.assertFalse(self.db.acquire_bot_lease(instance_id=self.b))
        self.assertFalse(self.db.refresh_bot_lease(instance_id=self.b))
        self.assertTrue(self.db.refresh_bot_lease(instance_id=self.a))
        self.assertEqual(self.db.bot_lease_owner()["instance_id"], self.a)

        with self.db.lock:
            c = self.db.conn.cursor()
            c.execute("UPDATE bot_polling_lease SET heartbeat_at = now() - interval '10 minutes' WHERE id = 1")
            self.db.conn.commit()

        self.assertTrue(self.db.acquire_bot_lease(instance_id=self.b))
        self.assertFalse(self.db.refresh_bot_lease(instance_id=self.a))
        self.assertEqual(self.db.bot_lease_owner()["instance_id"], self.b)


if __name__ == "__main__":
    unittest.main()
