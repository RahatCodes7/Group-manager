"""Dashboard menu catalog consistency (behavioral).

The /start dashboard advertises commands from a hand-written catalog merged
with the live handler registry. Guarantees under test (against the REAL handler registry
captured via FakeBot, not source patterns):

- every cataloged command is actually registered (no phantom commands);
- every registered command appears in the menu data (nothing hidden);
- menu entries are de-duplicated and carry name/desc/usage metadata.
"""
import unittest

import bot_handlers
import chat_activity
import dashboard_menu

try:
    from tests.fake_telegram import FakeBot
except ImportError:
    from fake_telegram import FakeBot


def _registered_commands():
    bot = FakeBot()
    bot_handlers.register_handlers(bot)
    chat_activity.register_chat_handlers(bot)
    return bot.registered_commands()


def _canonical(cmds):
    return {dashboard_menu._ALIAS_CANONICAL.get(c, c) for c in cmds}


class DashboardMenuConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw_registered = _registered_commands()
        cls.registered = _canonical(cls.raw_registered)

    def test_catalog_commands_are_all_registered(self):
        # Catalog entries use raw registered names (aliases included);
        # canonicalization happens only when the menu is rendered.
        catalog = {c["name"] for c in dashboard_menu._COMMANDS}
        phantom = catalog - self.raw_registered
        self.assertEqual(phantom, set(),
                         f"menu catalog advertises unregistered commands: {sorted(phantom)}")

    def test_every_registered_command_appears_in_menu(self):
        menu_names = {c["name"] for c in dashboard_menu._all_commands()}
        hidden = self.registered - menu_names
        self.assertEqual(hidden, set(),
                         f"registered commands missing from the menu: {sorted(hidden)}")

    def test_menu_advertises_no_unregistered_commands(self):
        menu_names = {c["name"] for c in dashboard_menu._all_commands()}
        phantom = menu_names - self.registered
        self.assertEqual(phantom, set(),
                         f"menu shows commands that do not exist: {sorted(phantom)}")

    def test_menu_entries_are_complete_and_deduped(self):
        cmds = dashboard_menu._all_commands()
        names = [c["name"] for c in cmds]
        self.assertEqual(len(names), len(set(names)), "duplicate menu entries")
        for c in cmds:
            self.assertTrue(c.get("desc"), f"/{c['name']} missing description")
            self.assertTrue(c.get("usage"), f"/{c['name']} missing usage")

    def test_registry_discovery_finds_registered_commands(self):
        scanned = set(dashboard_menu._registered_commands())
        self.assertTrue(scanned, "registry discovery returned nothing")
        self.assertEqual(len(scanned), len(dashboard_menu._registered_commands()),
                         "registry discovery results are not de-duplicated")
        missing = self.registered - _canonical(scanned)
        self.assertEqual(missing, set(),
                         f"registered but not found by menu registry discovery: {sorted(missing)}")

    def test_categories_cover_all_commands(self):
        by_cat = dashboard_menu._commands_by_category()
        total = sum(len(v) for v in by_cat.values())
        self.assertEqual(total, len(dashboard_menu._all_commands()))
        unknown = set(by_cat) - set(dashboard_menu._COMMAND_CATEGORIES)
        self.assertEqual(unknown, set(), f"unknown menu categories: {sorted(unknown)}")


if __name__ == "__main__":
    unittest.main()
