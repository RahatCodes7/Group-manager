"""Code hygiene regressions: mojibake, bare excepts, dashboard XSS."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class HygieneTests(unittest.TestCase):
    def test_no_mojibake_in_python_sources(self):
        bad = ("Ã", "â€", "ðŸ", "Â ")
        for path in ROOT.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for token in bad:
                with self.subTest(file=path.name, token=token):
                    self.assertNotIn(token, text, f"mojibake {token!r} in {path.name}")

    def test_no_bare_except(self):
        """`except:` also swallows KeyboardInterrupt/SystemExit."""
        for path in ROOT.glob("*.py"):
            with self.subTest(file=path.name):
                self.assertIsNone(
                    re.search(r"(?m)^\s*except\s*:", path.read_text(encoding="utf-8")),
                    f"bare `except:` in {path.name}",
                )

    def test_dashboard_defines_one_escaper(self):
        html = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("function esc("), 1,
                         "duplicate esc() definitions shadow each other")

    def test_dead_code_stays_removed(self):
        """Removed dead code must not creep back: unused ensure-sets, the
        never-called scheduled-messages stack, and replace_database stub."""
        import bot_handlers
        import database
        self.assertFalse(hasattr(bot_handlers, "_ensured_groups"))
        self.assertFalse(hasattr(bot_handlers, "_ensured_users"))
        for name in ("add_scheduled_message", "get_pending_scheduled_messages",
                     "update_scheduled_message_status", "replace_database"):
            self.assertFalse(hasattr(database.db, name), name)

    def test_dashboard_escapes_error_text(self):
        """Sync-job errors carry Telegram API text into innerHTML."""
        html = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("esc(j.error)", html)
        self.assertNotIn("${j.error}", html)


if __name__ == "__main__":
    unittest.main()
