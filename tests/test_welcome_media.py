"""Welcome-media /start behavior (dashboard_menu.send_start_dashboard).

Regression: with WELCOME_MEDIA pointing at a graph.org-hosted mp4 and
WELCOME_MEDIA_TYPE=Video, /start sent the TEXT dashboard only — the
send-by-URL failed inside Telegram's fetcher (CDN hotlink rules /
expired signed links / URL-fetch size limits) and the failure was a
silent server-side warning before the text fallback. The dashboard now
retries by downloading the file server-side and uploading it, and only
then falls back to text. These tests pin all three lanes plus the
no-media default and the file_id (non-URL) case.
"""
import io
import os
import unittest
from unittest.mock import patch

import dashboard_menu

try:
    from tests.fake_telegram import FakeBot, make_message, make_user
except ImportError:
    from fake_telegram import FakeBot, make_message, make_user

VIDEO_URL = "https://graph.org/file/abc123-welcome.mp4"


class _FakeResp:
    """Minimal urlopen() response: context manager + read(n)."""

    def __init__(self, data):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n is None or n < 0:
            return self._data
        return self._data[:n]


class WelcomeMediaTests(unittest.TestCase):
    def setUp(self):
        # _cfg is DB-first; make the DB answer empty so the env vars
        # under test are what _welcome_media() sees.
        p = patch.object(dashboard_menu.db, "get_config", return_value={})
        p.start()
        self.addCleanup(p.stop)
        self.bot = FakeBot()
        self.message = make_message(text="/start", from_user=make_user(777, "DELETE"))

    def _env(self, media, mtype):
        return patch.dict(os.environ,
                          {"WELCOME_MEDIA": media, "WELCOME_MEDIA_TYPE": mtype})

    def test_video_sent_by_url(self):
        with self._env(VIDEO_URL, "Video"):  # capital V: type is case-insensitive
            dashboard_menu.send_start_dashboard(self.bot, self.message)
        videos = self.bot.calls("send_video")
        self.assertEqual(len(videos), 1)
        _, args, kw = videos[0]
        self.assertEqual(args[0], self.message.chat.id)
        self.assertEqual(args[1], VIDEO_URL)
        self.assertIn("caption", kw)
        self.assertEqual(self.bot.calls("send_message"), [])

    def test_video_url_failure_retries_as_upload(self):
        seen = []

        def flaky(chat_id, media, **kw):
            seen.append(media)
            if len(seen) == 1:
                raise RuntimeError("Bad Request: failed to get HTTP URL content")

        self.bot.send_video = flaky
        with self._env(VIDEO_URL, "video"), \
                patch("dashboard_menu.urllib.request.urlopen",
                      return_value=_FakeResp(b"fake-video-bytes")) as urlopen:
            dashboard_menu.send_start_dashboard(self.bot, self.message)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], VIDEO_URL)
        self.assertIsInstance(seen[1], io.BytesIO)
        self.assertEqual(seen[1].getvalue(), b"fake-video-bytes")
        self.assertEqual(self.bot.calls("send_message"), [])

    def test_all_media_failures_fall_back_to_text(self):
        def always_fail(chat_id, media, **kw):
            raise RuntimeError("Bad Request: VIDEO_DOWNLOAD_FAILED")

        self.bot.send_video = always_fail
        with self._env(VIDEO_URL, "video"), \
                patch("dashboard_menu.urllib.request.urlopen",
                      side_effect=OSError("connection reset")):
            dashboard_menu.send_start_dashboard(self.bot, self.message)
        texts = self.bot.calls("send_message")
        self.assertEqual(len(texts), 1)
        self.assertIn("Welcome to", texts[0][1][1])

    def test_animation_dispatch(self):
        with self._env("https://example.com/clip.gif", "animation"):
            dashboard_menu.send_start_dashboard(self.bot, self.message)
        self.assertEqual(len(self.bot.calls("send_animation")), 1)
        self.assertEqual(self.bot.calls("send_message"), [])

    def test_no_media_configured_sends_text_only(self):
        with patch.dict(os.environ,
                        {"WELCOME_MEDIA": "", "WELCOME_MEDIA_TYPE": "photo"}):
            dashboard_menu.send_start_dashboard(self.bot, self.message)
        self.assertEqual(self.bot.calls("send_photo"), [])
        self.assertEqual(len(self.bot.calls("send_message")), 1)

    def test_file_id_failure_does_not_attempt_download(self):
        def always_fail(chat_id, media, **kw):
            raise RuntimeError("Bad Request: wrong file identifier")

        self.bot.send_photo = always_fail
        with self._env("FILEID123", "photo"), \
                patch("dashboard_menu.urllib.request.urlopen") as urlopen:
            dashboard_menu.send_start_dashboard(self.bot, self.message)
        urlopen.assert_not_called()
        self.assertEqual(len(self.bot.calls("send_message")), 1)


if __name__ == "__main__":
    unittest.main()
