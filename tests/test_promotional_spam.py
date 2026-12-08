"""Promotional-spam detection (bug: punctuation misread as emoji flooding).

The old regex included U+2000–U+206F (general punctuation). Ten dashes, curly
quotes, thin spaces or ellipses in ordinary prose were treated as emoji
flooding → the message was deleted, a warning added, and the author could be
banned. These tests pin the distinction between punctuation and pictographs.
"""
import unittest

from bot_handlers import detect_promotional_spam


class PromotionalSpamTests(unittest.TestCase):
    def test_punctuation_is_never_emoji_flooding(self):
        cases = [
            "The \u201cbest\u201d \u201cdeal\u201d \u2014 really \u2014 \u201cnow\u201d \u201cnow\u201d \u2013 \u2013 \u2026",
            "\u0986\u09ae\u09bf \u09ad\u09be\u09b2\u09cb \u0986\u099b\u09bf \u2014 \u09a4\u09c1\u09ae\u09bf \u0995\u09c7\u09ae\u09a8?",
            "\u2026" * 5 + "\u00a0" * 8,
            "hey everyone how are you all doing today",
            "\u0986\u09ae\u09bf \u09e7\u09e8\u09e9 \u099f\u09be\u0995\u09be \u2014 \u09e8\u09e6\u09e8\u09ea",
        ]
        for text in cases:
            with self.subTest(text=text[:30]):
                is_spam, reason = detect_promotional_spam(text)
                self.assertFalse(is_spam, f"false positive on prose: {reason!r}")

    def test_real_emoji_flood_is_caught(self):
        is_spam, reason = detect_promotional_spam("\U0001F600" * 12)
        self.assertTrue(is_spam)
        self.assertIn("flooding", reason.lower())

    def test_varied_emoji_in_prose_is_fine(self):
        is_spam, _ = detect_promotional_spam(
            "great \U0001F600 game \U0001F525 today \U0001F44D folks")
        self.assertFalse(is_spam)

    def test_emoji_plus_invite_link_is_promotional(self):
        is_spam, reason = detect_promotional_spam(
            "\U0001F600\U0001F525\U0001F44D\U0001F389\U0001F60D join t.me/scam")
        self.assertTrue(is_spam)
        self.assertIn("promotional", reason.lower())

    def test_emoji_without_link_is_allowed(self):
        is_spam, _ = detect_promotional_spam("\U0001F600\U0001F525\U0001F44D\U0001F389\U0001F60D")
        self.assertFalse(is_spam)


if __name__ == "__main__":
    unittest.main()
