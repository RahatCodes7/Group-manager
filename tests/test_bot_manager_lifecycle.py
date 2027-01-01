"""Behavioral BotManager lifecycle tests (regression: leaked scheduler thread).

Previously start/stop shared one threading.Event: clearing it on start
resurrected scheduler threads mid-sleep from prior runs, leaking one thread
per restart and firing duplicate Auto-Unban/Auto-Unmute messages. Each run
now owns its own stop event.

These tests drive the REAL BotManager with a fake TeleBot (polling blocks
until stop_polling) and a fake DB, so thread lifecycle is exercised for real.
"""
import os
import threading
import time
import unittest
from unittest.mock import patch

import bot_manager as bm
import tictactoe
try:
    from tests.fake_telegram import FakeDB, FakeTeleBot
except ImportError:
    from fake_telegram import FakeDB, FakeTeleBot


class BotManagerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._baseline = {t.ident for t in threading.enumerate()}
        FakeTeleBot.instances.clear()
        self.fakedb = FakeDB()
        self.fakedb.config = {"bot_token": "test-token", "is_running": True}
        self.manager = bm.BotManager()
        self._patches = [
            patch.object(bm, "db", self.fakedb),
            patch.object(bm.telebot, "TeleBot", FakeTeleBot),
            patch.object(tictactoe, "init_db", lambda: None),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(self._stop_patches)
        env = patch.dict(os.environ)
        env.start()
        os.environ.pop("BOT_TOKEN", None)
        self.addCleanup(env.stop)

    def _stop_patches(self):
        try:
            self.manager.stop_bot()
        finally:
            for p in reversed(self._patches):
                p.stop()

    def _extra_threads(self):
        return [t for t in threading.enumerate()
                if t.ident not in self._baseline and t.is_alive()
                and t is not threading.main_thread()]

    def test_start_stop_cycles_leak_no_threads(self):
        for cycle in range(3):
            self.assertTrue(self.manager.start_bot(), f"cycle {cycle + 1} start")
            self.assertIsNotNone(self.manager.thread)
            self.assertIsNotNone(self.manager.scheduler_thread)
            self.assertTrue(self.manager.stop_bot(), f"cycle {cycle + 1} stop")
            self.assertIsNone(self.manager.thread)
            self.assertIsNone(self.manager.scheduler_thread)
            self.assertIsNone(self.manager.bot)
            self.assertEqual(self._extra_threads(), [],
                             f"cycle {cycle + 1}: threads leaked after stop")
        self.assertEqual(len(FakeTeleBot.instances), 3,
                         "each start must construct a fresh TeleBot")

    def test_double_start_does_not_spawn_second_poller(self):
        self.assertTrue(self.manager.start_bot())
        first_thread = self.manager.thread
        first_scheduler = self.manager.scheduler_thread
        self.assertTrue(self.manager.start_bot())  # already running -> True
        self.assertIs(self.manager.thread, first_thread)
        self.assertIs(self.manager.scheduler_thread, first_scheduler)
        self.assertEqual(len(FakeTeleBot.instances), 1)

    def test_stop_without_start_is_safe(self):
        self.assertTrue(self.manager.stop_bot())
        self.assertEqual(FakeTeleBot.instances, [])

    def test_start_without_token_refused(self):
        self.fakedb.config = {"bot_token": "", "is_running": True}
        self.assertFalse(self.manager.start_bot())
        self.assertEqual(FakeTeleBot.instances, [])
        self.assertEqual(self._extra_threads(), [])

    def test_start_when_marked_stopped_refused(self):
        self.fakedb.config = {"bot_token": "test-token", "is_running": False}
        self.assertFalse(self.manager.start_bot())
        self.assertEqual(FakeTeleBot.instances, [])

    def test_each_generation_gets_fresh_stop_events(self):
        """The core fix: gen-1's event stays set; gen-2 gets a new object."""
        self.assertTrue(self.manager.start_bot())
        gen1_event = self.manager._scheduler_stop
        gen1_thread = self.manager.scheduler_thread
        self.assertTrue(self.manager.stop_bot())
        self.assertTrue(gen1_event.is_set())
        self.assertFalse(gen1_thread.is_alive())

        self.assertTrue(self.manager.start_bot())
        self.assertIsNot(self.manager._scheduler_stop, gen1_event)
        self.assertTrue(gen1_event.is_set(), "gen-1 event was cleared (resurrection bug)")
        self.assertFalse(gen1_thread.is_alive(), "gen-1 scheduler thread came back")

    def test_restart_replaces_threads_without_leaks(self):
        self.assertTrue(self.manager.start_bot())
        old_poll, old_sched = self.manager.thread, self.manager.scheduler_thread
        self.assertTrue(self.manager.restart_bot())
        self.assertIsNot(self.manager.thread, old_poll)
        self.assertIsNot(self.manager.scheduler_thread, old_sched)
        self.assertFalse(old_poll.is_alive())
        self.assertFalse(old_sched.is_alive())
        self.assertEqual(len(FakeTeleBot.instances), 2)

    def test_scheduler_sweep_unbans_expired_mutes(self):
        """The scheduler thread really runs: expired mute -> restrict + DB clear."""
        self.fakedb.expired_mutes = [{"chat_id": "-1001", "user_id": "555"}]
        self.assertTrue(self.manager.start_bot())
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.fakedb.called("unmute_user"):
                break
            time.sleep(0.05)
        self.assertEqual(self.fakedb.called("unmute_user"),
                         [("unmute_user", (-1001, 555), {})])
        bot = FakeTeleBot.instances[0]
        self.assertEqual(len(bot.calls("restrict_chat_member")), 1)

    def test_real_handlers_register_on_fake_bot(self):
        """Integration smoke: _start_bot_locked registers the real handlers."""
        self.assertTrue(self.manager.start_bot())
        bot = FakeTeleBot.instances[0]
        cmds = bot.registered_commands()
        for expected in ("ban", "unban", "mute", "resetwarn", "rankings"):
            self.assertIn(expected, cmds, f"/{expected} not registered")


if __name__ == "__main__":
    unittest.main()
