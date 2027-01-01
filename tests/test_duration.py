"""Shared duration parsing/formatting (duration.py).

These helpers were previously copy-pasted in bot_handlers (parse +
format) and bot_manager (settings parse) with identical unit tables;
the tests pin the unified behavior, including the settings-value
variants (plain numbers) that only the bot_manager copy accepted.
"""
import unittest

from duration import format_seconds, parse_duration, parse_duration_secs


class ParseDurationTests(unittest.TestCase):
    def test_all_units(self):
        cases = {"1m": 60, "2h": 7200, "1d": 86400, "1w": 604800,
                 "1mn": 2592000, "1y": 31536000, "30m": 1800}
        for text, expected in cases.items():
            with self.subTest(text=text):
                secs, disp = parse_duration(text)
                self.assertEqual(secs, expected)
                self.assertEqual(disp, text)

    def test_case_and_whitespace(self):
        self.assertEqual(parse_duration(" 1H "), (3600, "1h"))

    def test_invalid(self):
        for bad in ("", "10", "5x", "m5", "1.5h", None):
            with self.subTest(bad=bad):
                secs, err = parse_duration(bad)
                self.assertIsNone(secs)
                self.assertTrue(err)

    def test_bare_n_is_not_a_unit(self):
        # '5n' matches the regex shape ([mhdwny]) but 'n' alone is not a unit.
        secs, err = parse_duration("5n")
        self.assertIsNone(secs)
        self.assertTrue(err)


class ParseDurationSecsTests(unittest.TestCase):
    def test_settings_variants(self):
        self.assertEqual(parse_duration_secs("5m"), 300)
        self.assertEqual(parse_duration_secs("300"), 300)
        self.assertEqual(parse_duration_secs(300), 300)
        self.assertEqual(parse_duration_secs(300.0), 300)

    def test_empty_and_invalid_are_none(self):
        for val in (None, "", "   ", "abc", 0, "0", -5):
            with self.subTest(val=val):
                self.assertIsNone(parse_duration_secs(val))


class FormatSecondsTests(unittest.TestCase):
    def test_exact_multiples(self):
        cases = {60: "1m", 120: "2m", 3600: "1h", 7200: "2h", 86400: "1d",
                 604800: "1w", 2592000: "1mn", 31536000: "1y"}
        for secs, expected in cases.items():
            with self.subTest(secs=secs):
                self.assertEqual(format_seconds(secs), expected)

    def test_non_multiple_and_disabled(self):
        self.assertEqual(format_seconds(90), "90s")
        self.assertEqual(format_seconds(0), "disabled")
        self.assertEqual(format_seconds(None), "disabled")
        self.assertEqual(format_seconds(-1), "disabled")
        self.assertEqual(format_seconds("junk"), "disabled")

    def test_roundtrip(self):
        for text in ("5m", "2h", "1d", "1w", "3mn", "1y"):
            secs, _ = parse_duration(text)
            self.assertEqual(format_seconds(secs), text)


if __name__ == "__main__":
    unittest.main()
