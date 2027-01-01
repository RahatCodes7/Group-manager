"""Regression: /api/sync_group rejected supergroup IDs.

The dashboard submits real supergroup chat IDs ("-100123…"), but the endpoint
validated with `chat_id.isdigit()`, which is False for negative numbers — so
manual sync always redirected with InvalidGroupID while bulk sync (which
skips the check) worked.
"""
import os
import unittest

try:
    from fastapi.testclient import TestClient
    _HAVE_TESTCLIENT = True
except Exception:  # httpx not installed
    _HAVE_TESTCLIENT = False


def _reload_open_app():
    import importlib
    os.environ["ADMIN_PASSWORD"] = ""
    os.environ.pop("AUTH_REQUIRE_PASSWORD", None)
    os.environ.pop("DASHBOARD_PASSWORD", None)
    import app as appmod
    importlib.reload(appmod)
    return appmod


@unittest.skipUnless(_HAVE_TESTCLIENT, "starlette TestClient (httpx) not installed")
class SyncGroupValidationTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        os.environ.pop("ADMIN_PASSWORD", None)

    def _post(self, chat_id):
        appmod = _reload_open_app()
        c = TestClient(appmod.app, follow_redirects=False)
        return c.post("/api/sync_group", data={"chat_id": chat_id})

    def test_supergroup_id_is_accepted(self):
        r = self._post("-1001234567890")
        self.assertEqual(r.status_code, 303)
        self.assertNotIn("InvalidGroupID", r.headers.get("location", ""),
                         "supergroup ID rejected by endpoint validation")

    def test_plain_group_and_user_ids_accepted(self):
        for cid in ("-987654321", "123456789"):
            with self.subTest(chat_id=cid):
                r = self._post(cid)
                self.assertNotIn("InvalidGroupID", r.headers.get("location", ""))

    def test_garbage_ids_rejected(self):
        for cid in ("", "abc", "-100x", "12.5"):
            with self.subTest(chat_id=cid):
                r = self._post(cid)
                self.assertEqual(r.status_code, 303)
                self.assertIn("InvalidGroupID", r.headers.get("location", ""))


if __name__ == "__main__":
    unittest.main()
