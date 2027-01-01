"""Broadcast delivery: dashboard /api/broadcast + /setgroup invite blast.

Regressions pinned here:
- the dashboard form promises HTML but the endpoint escaped everything,
  so intended <b>/<a> markup arrived as literal text;
- an over-long message (>4096 chars) failed for EVERY recipient and
  the redirect still looked like success;
- Telegram 429s (flood limits) silently dropped recipients instead of
  waiting retry_after and retrying once;
- failures were invisible (bare `except: pass`, count-only feedback).
"""
import ast
import asyncio
import os
import pathlib
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import app as appmod
import bot_handlers
from user_errors import telegram_retry_after

try:
    from tests.fake_telegram import FakeBot, make_chat, make_message, make_user
except ImportError:
    from fake_telegram import FakeBot, make_chat, make_message, make_user


class _RecordingBot:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))


class _RateLimitedOnceBot(_RecordingBot):
    def __init__(self):
        super().__init__()
        self._tripped = False

    def send_message(self, chat_id, text, **kw):
        if not self._tripped:
            self._tripped = True
            raise RuntimeError("Too Many Requests: retry after 0")
        super().send_message(chat_id, text, **kw)


class _RejectHtmlBot(_RecordingBot):
    def send_message(self, chat_id, text, **kw):
        if "<b>BROADCAST</b>" in text:
            raise RuntimeError("Bad Request: can't parse entities")
        super().send_message(chat_id, text, **kw)


class TelegramRetryAfterTests(unittest.TestCase):
    def test_real_api_exception(self):
        from telebot.apihelper import ApiException
        e = ApiException("429", "Too Many Requests: retry after 7",
                         {"error_code": 429, "parameters": {"retry_after": 7}})
        self.assertEqual(telegram_retry_after(e), 7)

    def test_text_fallback_carriers_and_non_429(self):
        self.assertEqual(
            telegram_retry_after(RuntimeError("Too Many Requests: retry after 3")), 3)
        self.assertIsNone(telegram_retry_after(RuntimeError("chat not found")))
        e = SimpleNamespace(error_code=429,
                            result_json={"parameters": {"retry_after": 9}})
        self.assertEqual(telegram_retry_after(e), 9)
        e2 = SimpleNamespace(error_code=403, result={"parameters": {}})
        self.assertIsNone(telegram_retry_after(e2))


class BroadcastEndpointTests(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self._patches = [
            patch.object(appmod.db, "log_event",
                         lambda msg: self.logs.append(str(msg))),
            patch.object(appmod.bot_manager, "bot", _RecordingBot()),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(self._stop)
        self.bot = appmod.bot_manager.bot

    def _stop(self):
        for p in reversed(self._patches):
            p.stop()

    def _run(self, message, target="users", users=None, groups=None):
        patches = []
        if users is not None:
            patches.append(patch.object(appmod.db, "get_all_users",
                                        return_value=users))
        if groups is not None:
            patches.append(patch.object(appmod.db, "get_all_groups",
                                        return_value=groups))
        for p in patches:
            p.start()
        try:
            return asyncio.run(appmod.broadcast(message=message, target=target))
        finally:
            for p in reversed(patches):
                p.stop()

    def test_sends_html_to_all_users_and_counts(self):
        resp = self._run("<b>Sale</b> today", "users",
                         users={"111": {}, "222": {}})
        self.assertIn("BroadcastSentTo2", resp.headers["location"])
        self.assertEqual([c for c, _, _ in self.bot.sent], [111, 222])
        # HTML is honored (the form promises it), not escaped to literal text.
        self.assertIn("<b>Sale</b> today", self.bot.sent[0][1])
        self.assertTrue(any("2/2" in line for line in self.logs), self.logs)

    def test_groups_target(self):
        resp = self._run("hello groups", "groups", groups={"-100123": {}})
        self.assertIn("BroadcastSentTo1", resp.headers["location"])
        self.assertEqual(self.bot.sent[0][0], -100123)

    def test_429_is_retried_once(self):
        bot429 = _RateLimitedOnceBot()
        with patch.object(appmod.bot_manager, "bot", bot429):
            resp = self._run("hi all", "users", users={"111": {}, "222": {}})
        self.assertIn("BroadcastSentTo2", resp.headers["location"])
        self.assertEqual(len(bot429.sent), 2)

    def test_invalid_html_falls_back_to_escaped_plain(self):
        with patch.object(appmod.bot_manager, "bot", _RejectHtmlBot()):
            resp = self._run("<b>Sale</b>", "users", users={"111": {}})
            sent = appmod.bot_manager.bot.sent
        self.assertIn("BroadcastSentTo1", resp.headers["location"])
        self.assertIn("&lt;b&gt;Sale", sent[0][1])

    def test_empty_message_rejected(self):
        resp = self._run("   ", "users", users={"111": {}})
        self.assertIn("BroadcastEmpty", resp.headers["location"])
        self.assertEqual(self.bot.sent, [])

    def test_bot_not_running(self):
        with patch.object(appmod.bot_manager, "bot", None):
            resp = self._run("hi", "users", users={"111": {}})
        self.assertIn("BotNotRunning", resp.headers["location"])

    def test_long_message_capped_at_telegram_limit(self):
        resp = self._run("x" * 5000, "users", users={"111": {}})
        self.assertIn("BroadcastSentTo1", resp.headers["location"])
        self.assertTrue(all(len(t) <= 4096 for _, t, _ in self.bot.sent))


class SetgroupBroadcastTests(unittest.TestCase):
    def test_setgroup_broadcasts_invite_and_reports(self):
        bot = FakeBot()
        bot_handlers.register_handlers(bot)
        handler = bot.find_command_handler("setgroup")
        owner_id = 555
        configs = []
        with patch.object(bot_handlers.db, "get_all_users",
                          return_value={"111": {}, "222": {}}), \
             patch.object(bot_handlers.db, "get_config", return_value={}), \
             patch.object(bot_handlers.db, "update_config",
                          lambda k, v: configs.append((k, v))), \
             patch.dict(os.environ, {"OWNER_ID": str(owner_id)}):
            msg = make_message(
                text="/setgroup https://t.me/examplegroup",
                from_user=make_user(owner_id, "Owner", "owner"),
                chat=make_chat(owner_id, chat_type="private"),
            )
            handler(msg)
            # _broadcast_group runs on its own thread; wait for the
            # completion DM back to the owner.
            done = None
            deadline = time.time() + 10
            while time.time() < deadline:
                for _name, _chat_id, text, _kw in bot.sent:
                    if "Broadcast Complete" in text:
                        done = text
                if done:
                    break
                time.sleep(0.05)
        self.assertIsNotNone(done, f"no completion report; sent={bot.sent}")
        self.assertIn("Sent: 2", done)
        invites = [t for _n, _c, t, _k in bot.sent if "Join Our Main Group" in t]
        self.assertEqual(len(invites), 2)
        self.assertEqual(configs,
                         [("main_group_link", "https://t.me/examplegroup")])



class SyncDataEndpointTests(unittest.TestCase):
    def test_bulk_sync_queues_every_group(self):
        calls = []

        def fake_start(chat_id, reason=None, bot=None):
            calls.append((chat_id, reason))
            return (42, "queued")

        with patch.object(appmod.bot_manager, "bot", object()), \
             patch.object(appmod.db, "get_all_groups",
                          return_value={"-1001": {}, "-1002": {}}), \
             patch.object(appmod.db, "log_event", lambda msg: None), \
             patch.object(appmod.group_sync, "start_sync_job", fake_start):
            resp = asyncio.run(appmod.sync_data())
        self.assertIn("BulkSyncStarted", resp.headers["location"])
        self.assertEqual(calls, [("-1001", "bulk"), ("-1002", "bulk")])


class AwaitTrailerGuardTests(unittest.TestCase):
    """Regression guard for the broadcast bug class.

    `await run_blocking(f).keys()` applies .keys() to the COROUTINE
    (call trailers bind tighter than await), raising AttributeError
    at runtime — this is what silently broke /api/broadcast and
    /api/sync_data. Scan app.py for any await operand where a
    run_blocking(...) call is followed by a `.attr`/`[index]`
    trailer inside the same awaited expression.
    """

    def test_no_await_trailer_traps_in_app(self):
        src = (pathlib.Path(__file__).resolve().parent.parent / "app.py").read_text()
        tree = ast.parse(src)
        traps = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Await):
                continue
            seg = ast.get_source_segment(src, node) or ""
            idx = seg.find("run_blocking(")
            if idx < 0:
                continue
            depth = 0
            j = idx + len("run_blocking")
            while j < len(seg):
                ch = seg[j]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            rest = seg[j + 1:].lstrip() if j < len(seg) else ""
            if rest[:1] in (".", "["):
                traps.append((node.lineno, seg.strip()[:80]))
        self.assertEqual(traps, [], f"await-trailer traps in app.py: {traps}")

if __name__ == "__main__":
    unittest.main()
