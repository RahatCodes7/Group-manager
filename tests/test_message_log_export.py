"""message_log exporter/importer + CSV-formula-injection regression tests.

Exported chat text/usernames are attacker-controlled; a CSV cell starting
with =, +, -, @, |, % runs as a formula in Excel/Sheets. csv_safe must
prefix those with a text-marker quote while leaving ordinary text, JSON
and TXT exports untouched.
"""
import csv
import io
import unittest
from datetime import datetime, timezone

from message_log.exporter import build_export, csv_safe


def _row(**over):
    row = {
        "id": 1, "message_id": 10, "chat_id": "-1001", "chat_type": "group",
        "chat_title": "Room", "user_id": "42", "user_name": "Ann",
        "username": "ann", "content_type": "text", "text": "hello",
        "reply_to_message_id": None, "reply_to_user_name": None,
        "reply_to_text": None, "sent_at": datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc),
    }
    row.update(over)
    return row


class CsvSafeTests(unittest.TestCase):
    def test_formula_prefixes_are_neutralized(self):
        for payload in ("=2+5+cmd|' /C calc'!A0", "+2+5", "-2+5", "@SUM(1+1)",
                        "|calc", "%cmd"):
            self.assertTrue(csv_safe(payload).startswith("'"), payload)

    def test_whitespace_and_control_prefixed_formulas(self):
        for payload in ("  =cmd", "\t=cmd", "\r\n@cmd", "\x0b+cmd"):
            self.assertTrue(csv_safe(payload).startswith("'"), repr(payload))

    def test_inner_or_negative_number_text_untouched(self):
        self.assertEqual(csv_safe("hello =world"), "hello =world")
        self.assertEqual(csv_safe("a+b-c@d"), "a+b-c@d")
        self.assertEqual(csv_safe(""), "")
        self.assertEqual(csv_safe(None), None)
        self.assertEqual(csv_safe(42), 42)

    def test_csv_export_neutralizes_text_and_names(self):
        rows = [_row(text="=HYPERLINK(\"http://evil\",\"click\")",
                     user_name="@pwned", username="+evil", chat_title="-evil")]
        data, media, ext = build_export(rows, "csv", chat_title="-evil", chat_id="-1001")
        self.assertEqual((media, ext), ("text/csv", "csv"))
        parsed = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
        by_header = dict(zip(parsed[0], parsed[1]))
        self.assertTrue(by_header["text"].startswith("'="))
        self.assertTrue(by_header["user_name"].startswith("'@"))
        self.assertTrue(by_header["username"].startswith("'+"))
        self.assertTrue(by_header["chat_title"].startswith("'-"))

    def test_json_and_txt_exports_keep_raw_text(self):
        import json as _json
        rows = [_row(text="=not a formula here")]
        data, media, _ = build_export(rows, "json", chat_title="Room", chat_id="-1001")
        self.assertEqual(media, "application/json")
        self.assertEqual(_json.loads(data)["messages"][0]["text"], "=not a formula here")
        data, media, _ = build_export(rows, "txt", chat_title="Room", chat_id="-1001")
        self.assertEqual(media, "text/plain")
        self.assertIn("=not a formula here", data.decode("utf-8"))


class ImporterRoundTripTests(unittest.TestCase):
    """Importer parses Telegram JSON exports into the capture row shape."""

    def test_importer_extracts_messages_from_export_shape(self):
        from message_log.importer import build_rows

        payload = {
            "type": "private_supergroup", "id": 777, "name": "Room",
            "messages": [
                {"id": 1, "type": "message", "date": "2027-01-01T10:00:00",
                 "from": "Ann", "from_id": "user42", "text": "hi there"},
                {"id": 2, "type": "service", "date": "2027-01-01T10:01:00",
                 "from": "Ann", "from_id": "user42", "text": ""},
                {"id": 3, "type": "message", "date": "2027-01-01T10:02:00",
                 "from_id": "user43", "text": [{"type": "text", "text": "rich"}],
                 "reply_to_message_id": 1},
            ],
        }
        rows = build_rows(payload)
        self.assertEqual(len(rows), 2, "service messages must be skipped")
        by_id = {r["message_id"]: r for r in rows}
        self.assertEqual(by_id[1]["text"], "hi there")
        self.assertEqual(by_id[1]["user_id"], "42")       # 'user42' -> '42'
        self.assertEqual(by_id[1]["chat_id"], "-100777")  # supergroup mapping
        self.assertEqual(by_id[3]["text"], "rich")        # entities flattened
        self.assertEqual(by_id[3]["reply_to_user_name"], "Ann")


if __name__ == "__main__":
    unittest.main()
