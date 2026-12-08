"""Suite meta-test: the project must be importable and tests discoverable.

Guards against the classic 'tests exist but the app no longer imports' failure
that a green-but-stale suite hides.
"""
import importlib
import unittest


class SuiteHealthTests(unittest.TestCase):
    def test_core_modules_import(self):
        for mod in ("database", "bot_handlers", "chat_activity", "dashboard_menu",
                    "bot_manager", "group_sync", "memory_guard", "user_errors",
                    "filter_media", "tictactoe", "message_log.capture",
                    "message_log.exporter", "message_log.importer"):
            with self.subTest(module=mod):
                importlib.import_module(mod)

    def test_app_imports(self):
        importlib.import_module("app")

    def test_every_test_module_has_tests(self):
        import pathlib
        tests_dir = pathlib.Path(__file__).parent
        for path in tests_dir.glob("test_*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertIn("def test_", text, f"{path.name} defines no tests")


class DependencyPinTests(unittest.TestCase):
    """Deps must not be unbounded `>=` (bug: any rebuild could jump a major)."""

    def test_every_requirement_has_an_upper_bound_or_is_pinned(self):
        import pathlib, re
        req = (pathlib.Path(__file__).resolve().parent.parent / "requirements.txt").read_text()
        for line in req.splitlines():
            line = line.split("#")[0].strip()
            if not line:
                continue
            self.assertTrue(
                "<" in line or "==" in line,
                f"unbounded dependency (no upper bound / pin): {line}",
            )

    def test_lock_file_covers_every_runtime_dependency(self):
        import pathlib, re
        root = pathlib.Path(__file__).resolve().parent.parent
        req = (root / "requirements.txt").read_text()
        lock = (root / "requirements.lock").read_text()
        names = []
        for line in req.splitlines():
            line = line.split("#")[0].strip()
            if line:
                names.append(re.split(r"[<>=\[]", line)[0].strip().lower())
        locked = lock.lower()
        for n in names:
            with self.subTest(dep=n):
                self.assertIn(n.lower(), locked, f"{n} missing from requirements.lock")


if __name__ == "__main__":
    unittest.main()
