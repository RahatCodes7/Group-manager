"""Bot (/start) menu presentation after the UI refresh.

Pins the new hierarchy (header/divider/feature list), HTML-escaping of
user-controlled names, the conditional 🌐 Website button (only when a
public URL is configured — never a dead button), and page headers.
Callback data and catalog behavior are covered by test_dashboard_menu.
"""
import os
import unittest
from unittest.mock import patch

import dashboard_menu

try:
    from tests.fake_telegram import FakeBot
except ImportError:
    from fake_telegram import FakeBot


def _buttons(markup):
    return [b for row in markup.keyboard for b in row]


class MainMenuTextTests(unittest.TestCase):
    def test_greeting_and_structure(self):
        with patch.object(dashboard_menu.db, "get_config", return_value={}), \
             patch.dict(os.environ, {"BOT_NAME": "Manager Bot", "BOT_VERSION": ""}):
            text = dashboard_menu.build_main_menu_text("DELETE")
        self.assertIn("Hey <b>DELETE</b>", text)
        self.assertIn("<b>Manager Bot</b>", text)
        self.assertIn("─" * 17, text)
        self.assertIn("Tap a button below", text)
        # No configured version → header carries no fabricated version.
        self.assertTrue(text.splitlines()[0].endswith("</b>"), text.splitlines()[0])

    def test_names_are_escaped(self):
        with patch.object(dashboard_menu.db, "get_config", return_value={}), \
             patch.dict(os.environ, {"BOT_NAME": "<b>X</b>", "BOT_VERSION": ""}):
            text = dashboard_menu.build_main_menu_text("<script>")
        self.assertIn("&lt;b&gt;X&lt;/b&gt;", text)
        self.assertIn("&lt;script&gt;", text)


class MainMenuMarkupTests(unittest.TestCase):
    def _markup(self, **env):
        bot = FakeBot()
        with patch.dict(os.environ):
            for k in ("PUBLIC_URL", "LEADERBOARD_URL", "RENDER_EXTERNAL_URL"):
                os.environ.pop(k, None)
            os.environ.update(env)
            return dashboard_menu.build_main_menu_markup(bot)

    def test_no_website_button_without_public_url(self):
        buttons = _buttons(self._markup())
        self.assertFalse(any(b.text.startswith("🌐") for b in buttons))
        self.assertTrue(any(b.text.startswith("➕") for b in buttons),
                        "Add to Group stays (live username from get_me)")

    def test_website_button_when_public_url_configured(self):
        buttons = _buttons(self._markup(PUBLIC_URL="https://example.com/dash/"))
        web = [b for b in buttons if b.text.startswith("🌐")]
        self.assertEqual(len(web), 1)
        self.assertEqual(web[0].url, "https://example.com/dash")

    def test_invalid_public_url_ignored(self):
        buttons = _buttons(self._markup(PUBLIC_URL="notaurl"))
        self.assertFalse(any(b.text.startswith("🌐") for b in buttons))

    def test_callback_data_unchanged(self):
        callbacks = {b.callback_data for b in _buttons(self._markup()) if b.callback_data}
        self.assertTrue({"dm:commands", "dm:help", "dm:about", "dm:dev", "dm:updates"} <= callbacks)


class PageHeaderTests(unittest.TestCase):
    def test_category_page_header(self):
        with patch.object(dashboard_menu.db, "get_config", return_value={}):
            text = dashboard_menu._commands_category_text("admin", 0)
        self.assertIn("page 1 of", text)
        self.assertIn("─" * 17, text)

    def test_help_page_gets_header_body_preserved(self):
        text = dashboard_menu._help_page_text("faq")
        self.assertTrue(text.startswith("<b>❓ FAQ</b>"), text[:60])
        self.assertIn("WELCOME_MEDIA", text)  # factual body unchanged

    def test_about_page_grouped_and_honest_status(self):
        with patch.object(dashboard_menu.db, "get_config", return_value={}):
            text = dashboard_menu._about_text(FakeBot())
        self.assertIn("ABOUT", text)
        self.assertIn("Main features", text)
        self.assertIn("Under the hood", text)
        self.assertIn("🔴 <b>Status:</b> Not running", text)
        # Deduplicated feature list: leaderboard appears once.
        self.assertEqual(text.count("📊"), 1)


if __name__ == "__main__":
    unittest.main()
