"""message_log exporter/importer + CSV-formula-injection regression tests.

Exported chat text/usernames are attacker-controlled; a CSV cell starting
with =, +, -, @, |, % runs as a formula in Excel/Sheets. csv_safe must
prefix those with a text-marker quote while leaving ordinary text, JSON
and TXT exports untouched.
"""
import csv
import io
import os
import unittest
from datetime import datetime, timezone

from message_log.exporter import build_export, csv_safe, iter_export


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


class IterExportTests(unittest.TestCase):
    """Streaming exporter must produce identical content to build_export."""

    def _rows(self):
        return [
            _row(id=1, message_id=1, text="first"),
            _row(id=2, message_id=2, text="=formula", user_name="@evil",
                 reply_to_message_id=1, reply_to_text="first"),
            _row(id=3, message_id=3, text="third 🔥"),
        ]

    def test_csv_stream_matches_buffered(self):
        rows = self._rows()
        buffered, _, _ = build_export(rows, "csv", chat_title="Room", chat_id="-1001")
        streamed = "".join(iter_export(
            iter(rows), "csv", chat_title="Room", chat_id="-1001"))
        self.assertEqual(list(csv.reader(io.StringIO(streamed.encode("utf-8").decode("utf-8-sig")))),
                         list(csv.reader(io.StringIO(buffered.decode("utf-8-sig")))))

    def test_txt_stream_matches_buffered(self):
        rows = self._rows()
        buffered, _, _ = build_export(rows, "txt", chat_title="Room", chat_id="-1001")
        streamed = "".join(iter_export(iter(rows), "txt", chat_title="Room",
                                       chat_id="-1001", total=len(rows)))
        self.assertEqual(streamed.rstrip("\n"), buffered.decode("utf-8"))

    def test_json_stream_matches_buffered(self):
        import json as _json
        rows = self._rows()
        buffered, _, _ = build_export(rows, "json", chat_title="Room", chat_id="-1001")
        streamed = "".join(iter_export(iter(rows), "json", chat_title="Room",
                                       chat_id="-1001", total=len(rows)))
        got, want = _json.loads(streamed), _json.loads(buffered)
        got.pop("exported_at"); want.pop("exported_at")
        self.assertEqual(got, want)
        self.assertEqual(got["message_count"], 3)

    def test_csv_stream_is_lazy(self):
        """Header chunk must be producible without pulling any rows."""
        pulled = []

        def gen():
            for i in range(5):
                pulled.append(i)
                yield _row(id=i, message_id=i)

        it = iter_export(gen(), "csv", chat_title="R", chat_id="-1")
        first = next(it)
        self.assertTrue(first.startswith("\ufeffid,sent_at"))
        self.assertEqual(pulled, [], "rows pulled before first chunk requested")
        next(it)
        self.assertEqual(pulled, [0])


class ExportBatchPaginationTests(unittest.TestCase):
    def _fake_db(self, data, calls):
        import types
        from database import Database
        fake = Database.__new__(Database)

        def batch(self, chat_id, after_id=0, limit=1000):
            calls.append((after_id, limit))
            return [r for r in data if r["id"] > after_id][:limit]

        fake.export_messages_batch = types.MethodType(batch, fake)
        return fake

    def test_pagination_walks_all_rows_in_batches(self):
        data = [{"id": i} for i in range(1, 2501)]
        calls = []
        fake = self._fake_db(data, calls)
        rows = list(fake.iter_chat_messages_for_export("c"))
        self.assertEqual([r["id"] for r in rows], list(range(1, 2501)))
        self.assertEqual(calls, [(0, 1000), (1000, 1000), (2000, 1000)])

    def test_pagination_respects_max_rows(self):
        data = [{"id": i} for i in range(1, 5001)]
        calls = []
        fake = self._fake_db(data, calls)
        rows = list(fake.iter_chat_messages_for_export("c", max_rows=1500))
        self.assertEqual(len(rows), 1500)
        self.assertEqual(calls, [(0, 1000), (1000, 500)])


@unittest.skipUnless(bool(os.environ.get("DATABASE_URL", "").strip()),
                     "DATABASE_URL not set")
class ExportEndpointStreamingTests(unittest.TestCase):
    CHAT = "-100880999001"

    @classmethod
    def setUpClass(cls):
        from database import db
        cls.db = db
        cls._cleanup()
        for i in range(1, 4):
            db.save_chat_message({
                "chat_id": cls.CHAT, "chat_type": "supergroup",
                "chat_title": "Stream Room", "message_id": i,
                "user_id": "42", "user_name": "Ann", "username": "ann",
                "content_type": "text", "text": f"msg-{i}",
                "reply_to_message_id": None, "reply_to_user_name": "",
                "reply_to_text": "", "sent_at": 1798761600 + i,
            })

    @classmethod
    def _cleanup(cls):
        with cls.db.lock:
            c = cls.db.conn.cursor()
            c.execute("DELETE FROM chat_messages WHERE chat_id = %s", (cls.CHAT,))
            cls.db.conn.commit()

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    def _client(self):
        import importlib
        import app as appmod
        os.environ["ADMIN_PASSWORD"] = ""
        importlib.reload(appmod)
        from fastapi.testclient import TestClient
        return TestClient(appmod.app, follow_redirects=False)

    def test_csv_export_streams_seeded_rows(self):
        r = self._client().get(f"/api/messages/export?chat_id={self.CHAT}&format=csv")
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertIn("attachment", r.headers.get("content-disposition", ""))
        parsed = list(csv.reader(io.StringIO(r.text)))
        self.assertEqual(len(parsed), 4)  # header + 3 rows
        self.assertEqual([row[9] for row in parsed[1:]], ["msg-1", "msg-2", "msg-3"])

    def test_json_export_streams_with_count(self):
        import json as _json
        r = self._client().get(f"/api/messages/export?chat_id={self.CHAT}&format=json")
        self.assertEqual(r.status_code, 200, r.text[:300])
        payload = r.json()
        self.assertEqual(payload["message_count"], 3)
        self.assertEqual([m["text"] for m in payload["messages"]],
                         ["msg-1", "msg-2", "msg-3"])

    def test_bad_format_rejected(self):
        r = self._client().get(f"/api/messages/export?chat_id={self.CHAT}&format=xml")
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
