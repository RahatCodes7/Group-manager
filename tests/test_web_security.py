"""Web hardening regressions: CSRF, headers, proxy-aware IP, cookie flags.

- State-changing requests carrying the admin session cookie from a foreign
  Origin/Referer are rejected (403); same-site and header-less API clients
  pass; unauthenticated requests get the normal auth response, not CSRF 403.
- Responses carry baseline security headers; HSTS follows HTTPS.
- X-Forwarded-For is trusted only with TRUSTED_PROXY_COUNT set, and then
  from the right hop — spoofed prefixes cannot reset the login throttle.
- ADMIN_COOKIE_SECURE forces/forbids the Secure flag; default detects HTTPS
  (direct or X-Forwarded-Proto).
- GET /logout no longer mutates state (405); POST /logout logs out.
"""
import importlib
import os
import unittest

try:
    from fastapi.testclient import TestClient
    _HAVE_TESTCLIENT = True
except Exception:
    _HAVE_TESTCLIENT = False

_ENV_KEYS = ("ADMIN_PASSWORD", "DASHBOARD_PASSWORD", "AUTH_REQUIRE_PASSWORD",
             "TRUSTED_PROXY_COUNT", "ADMIN_COOKIE_SECURE")


def _reload(env):
    for k in _ENV_KEYS:
        os.environ.pop(k, None)
    os.environ.update(env)
    import app as appmod
    importlib.reload(appmod)
    return appmod


def _fake_request(peer, headers):
    from starlette.requests import Request
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (peer, 4242) if peer else None,
        "query_string": b"",
        "server": ("testserver", 80),
        "scheme": "http",
    }
    return Request(scope)


@unittest.skipUnless(_HAVE_TESTCLIENT, "starlette TestClient (httpx) not installed")
class WebSecurityTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        for k in _ENV_KEYS:
            os.environ.pop(k, None)
        import app as appmod
        importlib.reload(appmod)

    def _logged_client(self, env=None, base_url="http://testserver"):
        appmod = _reload({"ADMIN_PASSWORD": "s3cret", **(env or {})})
        c = TestClient(appmod.app, base_url=base_url, follow_redirects=False)
        r = c.post("/login", data={"password": "s3cret"})
        self.assertEqual(r.status_code, 303, r.text[:200])
        return appmod, c

    # ── CSRF ──────────────────────────────────────────────────────────
    def test_cross_site_post_with_cookie_is_rejected(self):
        _, c = self._logged_client()
        r = c.post("/logout", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        # Session still valid afterwards (logout was blocked, not executed)
        self.assertNotEqual(c.get("/").status_code, 302)

    def test_cross_site_api_post_with_cookie_is_rejected(self):
        _, c = self._logged_client()
        r = c.post("/api/toggle", headers={"Referer": "https://evil.example/page"})
        self.assertEqual(r.status_code, 403)

    def test_same_site_and_headerless_posts_pass(self):
        _, c = self._logged_client()
        r = c.post("/logout", headers={"Origin": "http://testserver"})
        self.assertEqual(r.status_code, 302)  # same-site: logout executed
        _, c2 = self._logged_client()
        r = c2.post("/logout")  # API-style client: no Origin/Referer
        self.assertEqual(r.status_code, 302)

    def test_unauthenticated_post_gets_auth_response_not_csrf(self):
        appmod = _reload({"ADMIN_PASSWORD": "s3cret"})
        c = TestClient(appmod.app, follow_redirects=False)
        r = c.post("/api/toggle", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 401)

    # ── logout method ─────────────────────────────────────────────────
    def test_get_logout_does_not_mutate(self):
        _, c = self._logged_client()
        self.assertEqual(c.get("/logout").status_code, 405)

    # ── security headers ──────────────────────────────────────────────
    def test_security_headers_present_on_public_endpoint(self):
        appmod = _reload({"ADMIN_PASSWORD": "s3cret"})
        c = TestClient(appmod.app, follow_redirects=False)
        r = c.get("/health")
        self.assertIn("default-src 'self'", r.headers.get("content-security-policy", ""))
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("x-frame-options"), "DENY")
        self.assertEqual(r.headers.get("referrer-policy"), "no-referrer")
        self.assertNotIn("strict-transport-security", r.headers)  # plain HTTP

    def test_hsts_set_over_https(self):
        appmod = _reload({"ADMIN_PASSWORD": "s3cret"})
        c = TestClient(appmod.app, base_url="https://testserver", follow_redirects=False)
        r = c.get("/health")
        self.assertIn("max-age=", r.headers.get("strict-transport-security", ""))

    # ── cookie Secure flag ────────────────────────────────────────────
    def test_cookie_secure_env_forces_flag_over_http(self):
        appmod = _reload({"ADMIN_PASSWORD": "s3cret", "ADMIN_COOKIE_SECURE": "1"})
        c = TestClient(appmod.app, follow_redirects=False)
        r = c.post("/login", data={"password": "s3cret"})
        set_cookie = "; ".join(r.headers.get_list("set-cookie"))
        self.assertIn("Secure", set_cookie)

    def test_cookie_secure_auto_on_https_and_off_on_http(self):
        _, c = self._logged_client(base_url="https://testserver")
        # _logged_client already logged in over https; inspect a fresh login
        appmod = _reload({"ADMIN_PASSWORD": "s3cret"})
        c = TestClient(appmod.app, base_url="https://testserver", follow_redirects=False)
        r = c.post("/login", data={"password": "s3cret"})
        self.assertIn("Secure", "; ".join(r.headers.get_list("set-cookie")))
        c2 = TestClient(appmod.app, follow_redirects=False)
        r = c2.post("/login", data={"password": "s3cret"})
        self.assertNotIn("secure", "; ".join(r.headers.get_list("set-cookie")).lower())

    # ── client IP / trusted proxies ───────────────────────────────────
    def test_untrusted_xff_is_ignored_by_default(self):
        appmod = _reload({})
        req = _fake_request("10.0.0.9", {"x-forwarded-for": "1.2.3.4"})
        self.assertEqual(appmod._client_ip(req), "10.0.0.9")

    def test_trusted_proxy_hop_selection_ignores_spoofed_prefix(self):
        appmod = _reload({"TRUSTED_PROXY_COUNT": "1"})
        # Attacker prepends 9.9.9.9; Render appends the real client 5.6.7.8.
        req = _fake_request("10.0.0.1", {"x-forwarded-for": "9.9.9.9, 5.6.7.8"})
        self.assertEqual(appmod._client_ip(req), "5.6.7.8")
        appmod = _reload({"TRUSTED_PROXY_COUNT": "2"})
        self.assertEqual(appmod._client_ip(req), "9.9.9.9")

    def test_login_throttle_table_is_bounded(self):
        appmod = _reload({})
        with appmod._login_lock:
            appmod._login_attempts.clear()
        for i in range(10050):
            appmod._record_login_failure(f"ip-{i}")
        with appmod._login_lock:
            self.assertLessEqual(len(appmod._login_attempts), 10000)


if __name__ == "__main__":
    unittest.main()
