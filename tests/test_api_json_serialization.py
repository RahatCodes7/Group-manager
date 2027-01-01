"""Regression: JSON endpoints 500'd on real DB rows containing datetimes.

psycopg2 returns `datetime` objects for TIMESTAMP columns. Endpoints built
with plain `JSONResponse(content=…)` (json.dumps) raised TypeError whenever
a row existed — /api/users failed as soon as any user was registered, and
/api/active_moderation would fail with any active mute/ban row. The empty-DB
CI database masked this.

DB-gated: skips without DATABASE_URL.
"""
import os
import unittest

try:
    from fastapi.testclient import TestClient
    _HAVE_TESTCLIENT = True
except Exception:
    _HAVE_TESTCLIENT = False

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())
_USER = 880123001
_CHAT = "-100880123001"


def _reload_open_app():
    import importlib
    os.environ["ADMIN_PASSWORD"] = ""
    os.environ.pop("AUTH_REQUIRE_PASSWORD", None)
    os.environ.pop("DASHBOARD_PASSWORD", None)
    import app as appmod
    importlib.reload(appmod)
    return appmod


@unittest.skipUnless(_HAVE_TESTCLIENT, "starlette TestClient (httpx) not installed")
@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class ApiJsonSerializationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from database import db
        cls.db = db
        db.delete_user(str(_USER))
        db.unmute_user(_CHAT, _USER)
        db.ensure_user(_USER, name="Serialisation Probe")
        db.mute_user(_CHAT, _USER, duration_seconds=3600, reason="probe", muted_by="test")

    @classmethod
    def tearDownClass(cls):
        cls.db.unmute_user(_CHAT, _USER)
        cls.db.delete_user(str(_USER))
        os.environ.pop("ADMIN_PASSWORD", None)

    def _client(self):
        appmod = _reload_open_app()
        return TestClient(appmod.app, follow_redirects=False)

    def test_users_endpoint_serializes_datetimes(self):
        r = self._client().get("/api/users")
        self.assertEqual(r.status_code, 200, r.text[:200])
        data = r.json()
        self.assertIn(str(_USER), data)

    def test_active_moderation_serializes_datetimes(self):
        r = self._client().get("/api/active_moderation")
        self.assertEqual(r.status_code, 200, r.text[:200])
        mutes = r.json().get("mutes", [])
        self.assertTrue(any(str(m.get("user_id")) == str(_USER) for m in mutes),
                        f"seeded mute missing from payload: {mutes!r}")


if __name__ == "__main__":
    unittest.main()
