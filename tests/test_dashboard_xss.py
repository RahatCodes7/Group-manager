"""Dashboard XSS regressions.

Stored group/user/message text is attacker-controlled (any Telegram user
can set a group title). It must never break out of JS string literals in
inline handlers:

- esc() (HTML escaping) is NOT sufficient inside onclick="fn('...')":
  the browser entity-decodes &#39; back to ' before executing, so
  deleteBadWord('${esc(w)}') was a stored-XSS hole. Fixed via escjs()
  (JS-escaping then HTML-escaping) / data-* delegation.
- Server-rendered onclick args now use the |jsattr Jinja filter
  (JSON literal with " entity-escaped) instead of '{{ g.name }}'.
- Sync jobs badge interpolated chat_id/status unescaped.

The Node test executes the *shipped* esc/escjs functions, then simulates
the browser pipeline (entity-decode the attribute, parse as JS with a
stubbed handler) and requires exactly one call with the exact payload.
"""
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import unittest

TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "templates", "dashboard.html")
with open(TEMPLATE, encoding="utf-8") as fh:
    DASHBOARD = fh.read()

_NODE = shutil.which("node")
_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


def _extract_fn(name):
    m = re.search(rf"^function {name}\(v\)\{{.*$", DASHBOARD, flags=re.M)
    assert m, f"{name}() not found in dashboard template"
    return m.group(0)


class DashboardXssSourceTests(unittest.TestCase):
    def test_no_esc_only_interpolation_in_js_strings(self):
        for pat in ("deleteBadWord('${esc(", "deleteFilter('${esc(",
                    "selectChat('${esc(", "revokeMute('${", "revokeBan('${",
                    "${j.chat_id} ${j.status}", "quickGroupMsg('{{ gid }}', '{{ g.name }}')",
                    "'{{ g.name|e }}'"):
            self.assertNotIn(pat, DASHBOARD, f"unsafe interpolation remains: {pat}")

    def test_safe_helpersare_used(self):
        self.assertIn("function escjs(", DASHBOARD)
        self.assertIn("deleteBadWord('${escjs(w)}')", DASHBOARD)
        self.assertIn("deleteFilter('${escjs(k)}')", DASHBOARD)
        self.assertIn('data-act="revokeMute"', DASHBOARD)
        self.assertIn("{{ gid|jsattr }}", DASHBOARD)
        self.assertIn("{{ g.name|jsattr }}", DASHBOARD)


@unittest.skipUnless(_NODE, "node not available to execute the shipped JS")
class EscjsExecutionTests(unittest.TestCase):
    PAYLOADS = [
        "plain",
        "a'b",
        'a"b',
        "a\\b",
        "\\'",
        "';alert('xss');//",
        'x",alert(1),"y',
        "line1\nline2",
        "tab\there",
        "trailing backslash\\",
        "</script><script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "&quot;already-entity&quot;",
        "emoji 🔥 'quoted'",
    ]

    def _run_node(self, program):
        r = subprocess.run([_NODE, "-e", program], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_escjs_round_trips_through_browser_pipeline(self):
        helpers = _extract_fn("esc") + "\n" + _extract_fn("escjs") + "\n"
        enc_program = helpers + (
            "const ps = JSON.parse(process.argv[1]);"
            "console.log(JSON.stringify(ps.map(p => escjs(p))));"
        )
        # node -e: args after the program land in argv[1..]
        r = subprocess.run([_NODE, "-e", enc_program, json.dumps(self.PAYLOADS)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        encoded = json.loads(r.stdout)
        self.assertEqual(len(encoded), len(self.PAYLOADS))

        for payload, attr_value in zip(self.PAYLOADS, encoded):
            # Browser: entity-decode the attribute, then parse the handler JS.
            decoded = html_lib.unescape(attr_value)
            program = (
                "let calls=[]; function deleteBadWord(v){calls.push(v);}"
                f"deleteBadWord('{decoded}');"
                "console.log(JSON.stringify(calls));"
            )
            calls = json.loads(self._run_node(program))
            self.assertEqual(calls, [payload],
                             f"payload {payload!r} broke out or was corrupted: {calls!r}")


class JsattrFilterTests(unittest.TestCase):
    """The |jsattr Jinja filter renders attribute-safe, round-tripping args."""

    def test_template_handlers_use_jsattr_and_round_trip(self):
        import app as appmod
        env = appmod.templates.env
        payload = 'x"\');alert(1);//\nnext & <b> &quot;lit&quot;'
        for fn in ("quickGroupMsg", "openGroupManage"):
            line = next(l for l in DASHBOARD.splitlines() if fn + "({{" in l)
            attr = line.split('onclick="')[1].split('" title=')[0]
            out = env.from_string('<button onclick="' + attr + '">x</button>').render(
                gid="-100999", g={"name": payload})
            # No raw double-quote inside the attribute value...
            inner_attr = out.split('onclick="')[1].rsplit('"', 1)[0]
            self.assertNotIn('"', inner_attr)
            # ...and after browser entity-decoding the JS args are exact.
            decoded = html_lib.unescape(out)
            args_src = decoded.split(fn + "(", 1)[1].rsplit(")", 1)[0]
            self.assertEqual(json.loads("[" + args_src + "]"), ["-100999", payload])


@unittest.skipUnless(bool(os.getenv("DATABASE_URL", "").strip()), "DATABASE_URL not set")
class DashboardEndToEndXssTests(unittest.TestCase):
    CHAT = "-100880777001"
    PAYLOAD = "x');alert('pwned');//"

    def test_hostile_group_name_cannot_break_out_of_handler(self):
        from database import db
        try:
            from fastapi.testclient import TestClient
        except Exception:
            self.skipTest("starlette TestClient (httpx) not installed")
        prev = os.environ.get("ADMIN_PASSWORD")
        os.environ["ADMIN_PASSWORD"] = ""
        try:
            import importlib
            import app as appmod
            importlib.reload(appmod)
            db.ensure_group(int(self.CHAT), name=self.PAYLOAD)
            r = TestClient(appmod.app, follow_redirects=False).get("/")
            self.assertEqual(r.status_code, 200, r.text[:200])
            self.assertNotIn("');alert('pwned", r.text)
            self.assertNotIn('"' + self.PAYLOAD, r.text)
        finally:
            db.delete_group(self.CHAT)
            if prev is None:
                os.environ.pop("ADMIN_PASSWORD", None)
            else:
                os.environ["ADMIN_PASSWORD"] = prev


if __name__ == "__main__":
    unittest.main()
