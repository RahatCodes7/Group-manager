"""Docs must match the code (bug: docs advertised commands that don't exist).

The admin welcome DM told new admins to use /filter, /word, /slowmode and
/groupset — none of which are registered. README tables also omitted real
commands. These tests fail if documentation drifts from the handler registry.
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _registered_commands():
    """The real command registry: run both registrars against a FakeBot and
    collect the commands they actually register (no source-pattern guessing)."""
    try:
        from tests.fake_telegram import FakeBot
    except ImportError:
        from fake_telegram import FakeBot
    import bot_handlers
    import chat_activity
    cmds = set()
    for register in (bot_handlers.register_handlers, chat_activity.register_chat_handlers):
        bot = FakeBot()
        register(bot)
        cmds.update(bot.registered_commands())
    return cmds


class DocumentationConsistencyTests(unittest.TestCase):
    #: commands the README may mention that are web routes, not bot commands
    NON_BOT = {"lb", "leaderboard", "login"}

    def test_readme_does_not_document_missing_commands(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        documented = {m.group(1) for m in re.finditer(r"`/([a-z0-9_]+)`", readme)}
        missing = documented - _registered_commands() - self.NON_BOT
        self.assertEqual(missing, set(), f"README documents unregistered commands: {sorted(missing)}")

    def test_admin_welcome_dm_lists_only_real_commands(self):
        src = (ROOT / "bot_handlers.py").read_text(encoding="utf-8")
        block = src[src.index("You've been added as an admin"):]
        block = block[:block.index("disable_web_page_preview") + 40]
        mentioned = {m.group(1) for m in re.finditer(r"/([a-z_]+)", block)}
        bogus = mentioned - _registered_commands()
        self.assertEqual(bogus, set(), f"admin welcome DM advertises non-existent commands: {sorted(bogus)}")

    def test_new_env_vars_are_documented(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
        for var in ("AUTH_REQUIRE_PASSWORD", "OWNER_ID", "ADMIN_SESSION_HOURS",
                    "TRUSTED_PROXY_COUNT", "ADMIN_COOKIE_SECURE",
                    "ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL", "LOG_RETENTION_DAYS"):
            with self.subTest(var=var):
                self.assertIn(var, readme)
                self.assertIn(var, env_example)

    def test_license_file_present(self):
        license_path = ROOT / "LICENSE"
        self.assertTrue(license_path.exists(), "LICENSE file missing (Dockerfile declares MIT)")
        text = license_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", text)
        self.assertIn("Permission is hereby granted", text)

    def test_deploy_guide_has_security_checklist(self):
        guide = (ROOT / "DEPLOY_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("Security checklist", guide)
        self.assertIn("AUTH_REQUIRE_PASSWORD", guide)


if __name__ == "__main__":
    unittest.main()
