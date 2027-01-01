"""Leaderboard image coverage: pure renderer + public endpoint caching.

generate_leaderboard_image returns PNG bytes (or None for no data). The
endpoint is public (embedded in /leaderboard) so it must 404 cleanly with
no data, serve image/png with X-Cache MISS then HIT when data exists
(the render is cached to stop CPU-exhaustion abuse).
"""
import os
import unittest

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
CHAT = "-100880666001"
CHAT_EMPTY = "-100880666002"


def _entries():
    return [
        {"user_id": "1", "display_name": "Ann", "username": "ann", "total_messages": 42},
        {"user_id": "2", "display_name": "Bo<b>ld & Co", "username": None, "total_messages": 7},
    ]


class GenerateLeaderboardImageTests(unittest.TestCase):
    def test_renders_png_bytes(self):
        from chat_activity import generate_leaderboard_image
        out = generate_leaderboard_image(_entries(), "OVERALL", "Room", total_msgs=49)
        self.assertIsInstance(out, (bytes, bytearray))
        self.assertTrue(bytes(out).startswith(PNG_MAGIC))

    def test_no_entries_returns_none(self):
        from chat_activity import generate_leaderboard_image
        self.assertIsNone(generate_leaderboard_image([], "OVERALL", "Room"))


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class RankingsImageEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from database import db
        cls.db = db
        cls._cleanup()
        db.ensure_group(int(CHAT), name="Image Room")
        with db.lock:
            c = db.conn.cursor()
            for uid, name, total in (("1", "Ann", 42), ("2", "Bob", 7)):
                c.execute(
                    "INSERT INTO chat_user_stats (group_id, user_id, display_name, username, total_messages) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (CHAT, uid, name, name.lower(), total))
            db.conn.commit()

    @classmethod
    def _cleanup(cls):
        with cls.db.lock:
            c = cls.db.conn.cursor()
            c.execute("DELETE FROM chat_user_stats WHERE group_id IN (%s, %s)",
                      (CHAT, CHAT_EMPTY))
            cls.db.conn.commit()
        cls.db.delete_group(CHAT)

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()
        os.environ.pop("ADMIN_PASSWORD", None)

    def _client(self):
        import importlib
        os.environ["ADMIN_PASSWORD"] = ""
        import app as appmod
        importlib.reload(appmod)
        try:
            from fastapi.testclient import TestClient
        except Exception:
            self.skipTest("starlette TestClient (httpx) not installed")
        return TestClient(appmod.app, follow_redirects=False)

    def test_no_data_is_404(self):
        r = self._client().get(f"/api/rankings/image?chat_id={CHAT_EMPTY}")
        self.assertEqual(r.status_code, 404)

    def test_seeded_chat_renders_png_and_caches(self):
        c = self._client()
        r1 = c.get(f"/api/rankings/image?chat_id={CHAT}")
        self.assertEqual(r1.status_code, 200, r1.text[:200])
        self.assertEqual(r1.headers.get("content-type"), "image/png")
        self.assertTrue(r1.content.startswith(PNG_MAGIC))
        self.assertEqual(r1.headers.get("x-cache"), "MISS")
        r2 = c.get(f"/api/rankings/image?chat_id={CHAT}")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.headers.get("x-cache"), "HIT")
        self.assertEqual(r1.content, r2.content)


if __name__ == "__main__":
    unittest.main()
