"""Auth & retention tests (bugs: open dashboard with no password, no rate limit,
static forever-cookie, unbounded message retention).

These exercise the real FastAPI app through Starlette's TestClient, so they
also guard the public-path allowlist. They need the optional `httpx` package
(Starlette's TestClient dependency); they skip cleanly when it is absent.
"""
import hashlib
import os
import time
import unittest

try:
    from fastapi.testclient import TestClient
    _HAVE_TESTCLIENT = True
except Exception:  # httpx not installed
    _HAVE_TESTCLIENT = False


def _reload_app(password, locked=False):
    """Import app with a specific env configuration (module-level constants)."""
    import importlib
    os.environ["ADMIN_PASSWORD"] = password
    if locked:
        os.environ["AUTH_REQUIRE_PASSWORD"] = "1"
    else:
        os.environ.pop("AUTH_REQUIRE_PASSWORD", None)
    import app as appmod
    importlib.reload(appmod)
    return appmod


@unittest.skipUnless(_HAVE_TESTCLIENT, "starlette TestClient (httpx) not installed")
class AuthTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        for k in ("ADMIN_PASSWORD", "AUTH_REQUIRE_PASSWORD",
                  "ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL"):
            os.environ.pop(k, None)

    def test_password_required_and_public_paths_stay_open(self):
        appmod = _reload_app("s3cret")
        c = TestClient(appmod.app, follow_redirects=False)
        self.assertEqual(c.get("/api/users").status_code, 401)
        self.assertEqual(c.get("/leaderboard").status_code, 200)
        health = c.get("/health")
        self.assertIn(health.status_code, (200, 503),
                      "health must answer (200=DB up, 503=DB down), not error")
        self.assertEqual(health.json().get("database"),
                         "connected" if health.status_code == 200 else "unavailable")

    def test_session_is_signed_and_tamper_proof(self):
        appmod = _reload_app("s3cret")
        c = TestClient(appmod.app, follow_redirects=False)
        r = c.post("/login", data={"password": "s3cret"})
        self.assertEqual(r.status_code, 303)
        cookie = r.cookies.get("admin_session")
        self.assertTrue(cookie, "no signed session issued")
        self.assertEqual(c.get("/api/users").status_code, 200)

        bad = TestClient(appmod.app, follow_redirects=False)
        bad.cookies.set("admin_session", cookie[:-3] + "abc")
        self.assertEqual(bad.get("/api/users").status_code, 401,
                         "tampered session was accepted")

        expired = TestClient(appmod.app, follow_redirects=False)
        expired.cookies.set("admin_session", f"{int(time.time()) - 10}.deadbeef")
        self.assertEqual(expired.get("/api/users").status_code, 401,
                         "expired session was accepted")

    # ── legacy static cookie: bounded migration window ────────────────
    def _legacy_client(self, appmod, deadline=None):
        if deadline is None:
            os.environ.pop("ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL", None)
        else:
            os.environ["ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL"] = deadline
        c = TestClient(appmod.app, follow_redirects=False)
        c.cookies.set("admin_auth", hashlib.sha256(b"s3cret").hexdigest())
        return c

    def test_legacy_cookie_rejected_by_default(self):
        """No migration window configured => forever-cookie is dead."""
        appmod = _reload_app("s3cret")
        c = self._legacy_client(appmod)
        r = c.get("/api/users")
        self.assertEqual(r.status_code, 401)
        self.assertFalse(r.cookies.get("admin_session"))

    def test_legacy_cookie_upgraded_within_migration_window(self):
        appmod = _reload_app("s3cret")
        c = self._legacy_client(appmod, str(int(time.time()) + 3600))
        try:
            r = c.get("/api/users")
            self.assertEqual(r.status_code, 200)
            session = r.cookies.get("admin_session")
            self.assertTrue(session, "legacy cookie not upgraded inside window")
            # The minted signed session authenticates on its own.
            c2 = TestClient(appmod.app, follow_redirects=False)
            c2.cookies.set("admin_session", session)
            self.assertEqual(c2.get("/api/users").status_code, 200)
        finally:
            os.environ.pop("ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL", None)

    def test_legacy_cookie_rejected_after_deadline(self):
        appmod = _reload_app("s3cret")
        c = self._legacy_client(appmod, str(int(time.time()) - 10))
        try:
            self.assertEqual(c.get("/api/users").status_code, 401)
        finally:
            os.environ.pop("ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL", None)

    def test_public_path_does_not_mint_session_from_garbage_legacy_cookie(self):
        """Regression: any admin_auth cookie used to be exchanged for a valid
        session on any response (even public /health) without validation."""
        appmod = _reload_app("s3cret")
        os.environ["ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL"] = str(int(time.time()) + 3600)
        try:
            c = TestClient(appmod.app, follow_redirects=False)
            c.cookies.set("admin_auth", "garbage-not-the-verifier")
            r = c.get("/health")
            self.assertFalse(r.cookies.get("admin_session"),
                             "session minted from an invalid legacy cookie")
            self.assertEqual(c.get("/api/users").status_code, 401)
        finally:
            os.environ.pop("ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL", None)

    def test_get_toggle_no_longer_mutates(self):
        appmod = _reload_app("s3cret")
        c = TestClient(appmod.app, follow_redirects=False)
        c.post("/login", data={"password": "s3cret"})
        self.assertEqual(c.get("/api/toggle").status_code, 405)

    def test_fail_closed_when_no_password(self):
        appmod = _reload_app("", locked=True)
        c = TestClient(appmod.app, follow_redirects=False)
        self.assertEqual(c.get("/api/users").status_code, 503)
        self.assertEqual(c.get("/leaderboard").status_code, 200)
        health = c.get("/health")
        self.assertIn(health.status_code, (200, 503),
                      "health must answer (200=DB up, 503=DB down), not error")
        self.assertEqual(health.json().get("database"),
                         "connected" if health.status_code == 200 else "unavailable")

    def test_health_reports_db_outage_as_503(self):
        """A dead database must not report status=ok to healthchecks."""
        appmod = _reload_app("s3cret")
        c = TestClient(appmod.app, follow_redirects=False)
        orig = appmod._db_alive_sync
        try:
            appmod._db_alive_sync = lambda: False
            r = c.get("/health")
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json().get("database"), "unavailable")
            appmod._db_alive_sync = lambda: True
            r = c.get("/health")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json().get("status"), "ok")
        finally:
            appmod._db_alive_sync = orig

    def test_login_rate_limited(self):
        appmod = _reload_app("s3cret")
        appmod._login_attempts.clear()
        c = TestClient(appmod.app, follow_redirects=False)
        for _ in range(appmod._LOGIN_MAX_ATTEMPTS):
            c.post("/login", data={"password": "wrong"})
        r = c.post("/login", data={"password": "wrong"})
        self.assertIn("throttled", r.headers.get("location", ""))


class RetentionTests(unittest.TestCase):
    def test_default_retention_is_bounded(self):
        from message_log import capture
        os.environ.pop("MESSAGE_LOG_RETENTION_DAYS", None)
        self.assertEqual(capture._retention_days(), capture.DEFAULT_RETENTION_DAYS)
        self.assertGreater(capture.DEFAULT_RETENTION_DAYS, 0)

    def test_zero_means_keep_forever(self):
        from message_log import capture
        os.environ["MESSAGE_LOG_RETENTION_DAYS"] = "0"
        try:
            self.assertEqual(capture._retention_days(), 0)
        finally:
            os.environ.pop("MESSAGE_LOG_RETENTION_DAYS", None)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(_HAVE_TESTCLIENT, "starlette TestClient (httpx) not installed")
@unittest.skipUnless(os.getenv("DATABASE_URL", "").strip(), "DATABASE_URL not set — needs seeded rankings")
class LeaderboardImageCacheTests(unittest.TestCase):
    """The public leaderboard image must not re-render on every request."""

    def test_repeated_requests_hit_the_cache(self):
        appmod = _reload_app("")          # open mode; endpoint is public anyway
        appmod._IMAGE_CACHE.clear()
        from database import db
        db.track_chat_message(-1009001, 7, "Cached", "cached", "2026-12-07", "2026-12-01", [], [])
        c = TestClient(appmod.app)
        first = c.get("/api/rankings/image", params={"chat_id": "-1009001", "mode": "overall"})
        second = c.get("/api/rankings/image", params={"chat_id": "-1009001", "mode": "overall"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers.get("x-cache"), "MISS")
        self.assertEqual(second.headers.get("x-cache"), "HIT")
        self.assertIn("max-age", second.headers.get("cache-control", ""))


class FontDiscoveryTests(unittest.TestCase):
    """Leaderboard fonts must be found even on a bare container (bug: no fonts
    in python:3.11-slim -> non-Latin names rendered as tofu)."""

    def test_bundled_fonts_dir_is_searched(self):
        import chat_activity as ca
        dirs = ca._font_dirs()
        self.assertTrue(any(d.rstrip("/").endswith("/fonts") for d in dirs),
                        f"bundled fonts/ dir not searched: {dirs}")

    def test_bundled_latin_font_resolves(self):
        import chat_activity as ca
        ca._FONT_PATHS_CACHE.clear()
        self.assertTrue(ca._get_font_paths("latin"), "no latin font resolved from fonts/")

    def test_font_dir_env_override_wins(self):
        import chat_activity as ca, os, tempfile
        with tempfile.TemporaryDirectory() as d:
            os.environ["FONT_DIR"] = d
            try:
                self.assertEqual(ca._font_dirs()[0], d)
            finally:
                os.environ.pop("FONT_DIR", None)

    def test_leaderboard_renders_non_empty_png(self):
        import chat_activity as ca
        entries = [{"user_id": "1", "display_name": "Alice", "total_messages": 10},
                   {"user_id": "2", "display_name": "Bob", "total_messages": 5}]
        img = ca.generate_leaderboard_image(entries, "OVERALL", "Group", total_msgs=15)
        self.assertIsNotNone(img)
        self.assertGreater(len(img), 10000, "image suspiciously small/blank")
