"""Import-time side-effect regressions.

- Numeric env typos must not crash boot (env_parse falls back to defaults).
- Importing database/bot_handlers/app must perform NO database I/O:
  Database connects+migrates lazily on first operation, and tic-tac-toe
  table init moved from import time to lifespan/bot-start (it previously
  ran twice at boot — once in app.py, once in bot_handlers.py — each
  wrapped in a bare `except: pass`).
"""
import os
import subprocess
import sys
import unittest

REPO = os.path.join(os.path.dirname(__file__), "..")
_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


class EnvParseTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in
                       ("T_INT", "T_FLOAT", "ADMIN_SESSION_HOURS")}

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_int_valid_empty_and_missing(self):
        from env_parse import env_int
        os.environ["T_INT"] = "42"
        self.assertEqual(env_int("T_INT", 7), 42)
        os.environ["T_INT"] = "  "
        self.assertEqual(env_int("T_INT", 7), 7)
        os.environ.pop("T_INT")
        self.assertEqual(env_int("T_INT", 7), 7)

    def test_int_garbage_falls_back_instead_of_crashing(self):
        from env_parse import env_int
        for bad in ("720h", "abc", "1.2.3", "0x10"):
            os.environ["T_INT"] = bad
            self.assertEqual(env_int("T_INT", 720), 720, bad)

    def test_int_tolerates_float_strings_and_clamps(self):
        from env_parse import env_int
        os.environ["T_INT"] = "720.0"
        self.assertEqual(env_int("T_INT", 7), 720)
        os.environ["T_INT"] = "-5"
        self.assertEqual(env_int("T_INT", 7, min_value=1), 1)
        os.environ["T_INT"] = "999"
        self.assertEqual(env_int("T_INT", 7, max_value=10), 10)

    def test_float_parsing(self):
        from env_parse import env_float
        os.environ["T_FLOAT"] = "2.5"
        self.assertEqual(env_float("T_FLOAT", 4.0), 2.5)
        os.environ["T_FLOAT"] = "fast"
        self.assertEqual(env_float("T_FLOAT", 4.0), 4.0)


class LazyDatabaseTests(unittest.TestCase):
    def test_construction_does_not_connect(self):
        from database import Database
        db = Database()
        self.assertIsNone(db._pool, "pool created at construction (import-time I/O)")
        self.assertFalse(db._initialized)

    @unittest.skipUnless(_HAS_DB, "DATABASE_URL not set")
    def test_first_operation_initializes(self):
        from database import Database
        db = Database()
        self.assertTrue(db._check_conn())
        self.assertTrue(db._initialized)
        self.assertIsNotNone(db._pool)

    @unittest.skipIf(_HAS_DB, "DATABASE_URL is set in this environment")
    def test_first_operation_without_database_url_fails_softly(self):
        from database import Database
        db = Database()
        self.assertFalse(db._check_conn())   # no raise, no crash
        self.assertFalse(db._initialized)    # retried on next operation


def _run_import(code, env_overrides):
    env = dict(os.environ)
    env.pop("DATABASE_URL", None)
    env.pop("ADMIN_PASSWORD", None)
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, env=env,
        capture_output=True, text=True, timeout=90)


class ImportSideEffectFreeTests(unittest.TestCase):
    def test_import_database_and_handlers_without_database_url(self):
        r = _run_import(
            "import database, bot_handlers;"
            "assert database.db._pool is None;"
            "print('IMPORT_OK')",
            {})
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("IMPORT_OK", r.stdout)
        out = r.stdout + r.stderr
        self.assertNotIn("PostgreSQL connection failed", out)
        self.assertNotIn("PostgreSQL database connected", out)
        self.assertNotIn("TTT DB init error", out)

    def test_import_app_with_unreachable_database_url_is_io_free(self):
        """Even with DATABASE_URL set, importing app must not connect."""
        bogus = "postgresql://postgres@/groupbot_test?host=/tmp/__no_such_pg_dir__"
        r = _run_import(
            "import app; assert app.db._pool is None; print('IMPORT_OK')",
            {"DATABASE_URL": bogus, "ADMIN_PASSWORD": ""})
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("IMPORT_OK", r.stdout)
        out = r.stdout + r.stderr
        self.assertNotIn("PostgreSQL connection failed", out)
        self.assertNotIn("PostgreSQL database connected", out)
        self.assertNotIn("migration", out.lower())


if __name__ == "__main__":
    unittest.main()
