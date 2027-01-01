"""Hot-path regressions: per-message Telegram API + DB write amplification.

`all_messages` runs for every group message. It previously made a live
`get_chat_member` API call (is_admin) and two ensure_group writes per
message. The cached variants must cut those repetitions while command
handlers keep fresh admin lookups.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import bot_handlers


class _CountingBot:
    def __init__(self, status="member", fail_first=0):
        self.status = status
        self.fail_first = fail_first
        self.calls = 0

    def get_chat_member(self, chat_id, user_id):
        self.calls += 1
        if self.fail_first > 0:
            self.fail_first -= 1
            raise RuntimeError("Telegram API flaky")
        return SimpleNamespace(status=self.status)


class IsAdminCacheTests(unittest.TestCase):
    CHAT = -100555000111

    def test_cached_lookup_avoids_repeat_api_calls(self):
        bot = _CountingBot(status="administrator")
        self.assertTrue(bot_handlers.is_admin(bot, self.CHAT, 42, use_cache=True))
        self.assertTrue(bot_handlers.is_admin(bot, self.CHAT, 42, use_cache=True))
        self.assertTrue(bot_handlers.is_admin(bot, self.CHAT, 42, use_cache=True))
        self.assertEqual(bot.calls, 1)

    def test_cache_is_per_user_and_per_chat(self):
        bot = _CountingBot(status="member")
        bot_handlers.is_admin(bot, self.CHAT, 1001, use_cache=True)
        bot_handlers.is_admin(bot, self.CHAT, 1002, use_cache=True)
        bot_handlers.is_admin(bot, self.CHAT + 1, 1001, use_cache=True)
        self.assertEqual(bot.calls, 3)

    def test_default_lookup_is_always_fresh(self):
        """Command/permission paths must not use the cache by default."""
        bot = _CountingBot(status="administrator")
        bot_handlers.is_admin(bot, self.CHAT, 77)          # prime nothing
        bot.status = "member"
        self.assertFalse(bot_handlers.is_admin(bot, self.CHAT, 77))
        self.assertEqual(bot.calls, 2)

    def test_api_failure_is_not_cached(self):
        bot = _CountingBot(status="creator", fail_first=1)
        self.assertFalse(bot_handlers.is_admin(bot, self.CHAT, 88, use_cache=True))
        self.assertTrue(bot_handlers.is_admin(bot, self.CHAT, 88, use_cache=True))
        self.assertEqual(bot.calls, 2, "transient failure was cached for 2 minutes")


class EnsureGroupCachedTests(unittest.TestCase):
    def test_repeated_messages_do_not_rewrite_group_row(self):
        calls = []
        stub_db = SimpleNamespace(ensure_group=lambda cid, name=None: calls.append((cid, name)))
        with patch.object(bot_handlers, "db", stub_db):
            bot_handlers._recently_ensured_groups.pop("424242", None)
            for _ in range(5):
                bot_handlers._ensure_group_cached(424242, name="Room")
            bot_handlers._ensure_group_cached(424243, name="Other")
        self.assertEqual(calls, [(424242, "Room"), (424243, "Other")])


if __name__ == "__main__":
    unittest.main()
