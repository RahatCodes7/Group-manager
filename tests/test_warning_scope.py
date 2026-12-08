"""Regression tests for WARNING RESET SCOPING (bug: cross-group wipe).

`warn_reset_user(user_id)` deactivates warnings for the user in EVERY chat;
`warn_reset_chat(chat_id, user_id)` deactivates them for one chat only.

Group-scoped flows must use the latter:
  * the warn-limit punishment (_warn_punishment)
  * /resetwarn, /clearwarn, /resetwarnings   (cmd_removewarn)
  * the dashboard remote "warn" action when the limit is reached

Otherwise a punishment in group A silently erases warnings the user earned in
groups B and C.

These tests assert the SOURCE of those functions calls the chat-scoped method.
"""
import inspect
import re
import unittest

import bot_handlers
import app  # noqa: F401  (import must succeed for the endpoint check)


class WarningScopeTests(unittest.TestCase):
    def test_warn_punishment_is_chat_scoped(self):
        src = inspect.getsource(bot_handlers._warn_punishment)
        self.assertIn("db.warn_reset_chat(chat_id, t_id)", src)
        self.assertNotIn("db.warn_reset_user(", src,
                         "punishment must not wipe warnings in other groups")

    def test_resetwarn_command_is_chat_scoped(self):
        src = inspect.getsource(bot_handlers.register_handlers)
        # the /resetwarn implementation lives inside register_handlers
        self.assertIn("db.warn_reset_chat(chat_id, t_id)", src)
        # ... and the group command block must not use the global reset
        reset_block = src[src.index("if cmd in ('resetwarn'"):]
        reset_block = reset_block[:reset_block.index("else:")]
        self.assertNotIn("warn_reset_user", reset_block)

    def test_global_reset_only_used_by_explicit_dashboard_action(self):
        """The global reset must exist, but only the dashboard's explicit
        '/api/reset_warnings' endpoint (all groups, user-initiated) uses it."""
        app_src = inspect.getsource(app.reset_warnings)
        self.assertIn("warn_reset_user", app_src)

        remote = inspect.getsource(app.remote_action)
        self.assertRegex(remote, r"(?:db\.warn_reset_chat,?\s*\(?chat_id, target_id_val|db\.warn_reset_chat, chat_id, target_id_val)")
        self.assertNotIn("warn_reset_user, target_id_val", remote)


if __name__ == "__main__":
    unittest.main()
