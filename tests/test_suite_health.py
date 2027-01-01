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
        import pathlib
        req = (pathlib.Path(__file__).resolve().parent.parent / "requirements.txt").read_text()
        for line in req.splitlines():
            line = line.split("#")[0].strip()
            if not line:
                continue
            self.assertTrue(
                "<" in line or "==" in line,
                f"unbounded dependency (no upper bound / pin): {line}",
            )

    def test_lock_pins_satisfy_requirements_txt(self):
        """Every direct lock pin must satisfy requirements.txt specifiers.

        Regression: the hand-edited lock once pinned aiofiles==25.1.0
        against txt's <25.0, so Docker (lock) and CI (txt) ran different
        dependency sets than the tested ranges allowed.
        """
        import pathlib
        try:
            from packaging.requirements import Requirement
            from packaging.version import Version
        except ImportError:
            self.skipTest("packaging not installed")
        root = pathlib.Path(__file__).resolve().parent.parent
        specs = {}
        for line in (root / "requirements.txt").read_text().splitlines():
            line = line.split("#")[0].strip()
            if line:
                r = Requirement(line)
                specs[r.name.lower()] = r.specifier
        for line in (root / "requirements.lock").read_text().splitlines():
            line = line.split("#")[0].strip()
            if "==" not in line:
                continue
            name, _, ver = line.partition("==")
            key = name.strip().lower()
            if key in specs:
                self.assertTrue(
                    specs[key].contains(Version(ver.strip()), prereleases=True),
                    f"{name}=={ver.strip()} violates requirements.txt ({specs[key]})")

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
