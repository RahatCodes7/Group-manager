# NOTE: .env loading happens in database.py (imported below) so the bot and
# dashboard share one code path; do not load_dotenv() again here.

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Form, Response
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import uvicorn
import os
import re
import html
import asyncio
from typing import Optional

from database import db
from bot_manager import bot_manager
import group_sync
import telebot.types as tg_types
import hashlib
import hmac
import time as _time
import threading
from urllib.parse import urlparse
from tictactoe import init_db
from user_errors import friendly_error, telegram_retry_after
from env_parse import env_int
import logging

logger = logging.getLogger(__name__)

# Tic-tac-toe tables are created in lifespan startup (_startup_sync), not at
# import time: importing this module must not perform DB I/O.

# Admin panel protection (set ADMIN_PASSWORD or DASHBOARD_PASSWORD in env to enable)
ADMIN_PASSWORD = (os.getenv("ADMIN_PASSWORD") or os.getenv("DASHBOARD_PASSWORD") or "").strip()

# ─────────────────────────────────────────────────────────────
# FAIL-CLOSED AUTH MODE
# ─────────────────────────────────────────────────────────────
# This bot stores EVERY group message and private DM (see message_log/).
# With no ADMIN_PASSWORD the dashboard used to be world-readable. Setting
# AUTH_REQUIRE_PASSWORD=1 (recommended for public deployments) makes the
# dashboard refuse to serve data instead of serving it unauthenticated.
AUTH_REQUIRE_PASSWORD = (
    os.getenv("AUTH_REQUIRE_PASSWORD", "").strip().lower() in ("1", "true", "yes", "on")
)

SESSION_COOKIE = "admin_session"
SESSION_TTL_SECONDS = env_int("ADMIN_SESSION_HOURS", 720, min_value=1) * 3600


def _auth_locked() -> bool:
    """True when the dashboard must refuse access because no password is set
    and fail-closed mode is enabled."""
    return AUTH_REQUIRE_PASSWORD and not ADMIN_PASSWORD


def _password_verifier_v1() -> str:
    """Legacy static cookie value (pre-session). It never expires on its own,
    so it is honored only inside the ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL
    window (see _legacy_cookie_accepted) and then upgraded to a signed,
    expiring session. Outside the window it is rejected outright."""
    return hashlib.sha256(ADMIN_PASSWORD.encode()).hexdigest()


def _legacy_cookie_accepted() -> bool:
    """True while the legacy admin_auth cookie may still be honored.

    ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL is a unix timestamp or an ISO-8601
    UTC datetime. Unset/invalid/past => the legacy cookie is dead and only
    signed sessions authenticate. Read per-call so the deadline can be
    extended or revoked without a restart.
    """
    raw = os.getenv("ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL", "").strip()
    if not raw:
        return False
    try:
        deadline = float(raw)
    except ValueError:
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        deadline = dt.timestamp()
    return _time.time() < deadline


def _legacy_cookie_valid(request: Request) -> bool:
    """True when the request carries the correct legacy admin_auth value."""
    if not ADMIN_PASSWORD:
        return False
    legacy = request.cookies.get("admin_auth", "")
    return bool(legacy) and hmac.compare_digest(legacy, _password_verifier_v1())


def _session_valid(request: Request) -> bool:
    """Validate the signed session cookie `expiry.signature` (HMAC over the
    expiry, keyed with the admin password). Not a static forever-token, and it
    can be invalidated by rotating ADMIN_PASSWORD."""
    if not ADMIN_PASSWORD:
        return False
    raw = request.cookies.get(SESSION_COOKIE, "")
    try:
        exp_s, sig = raw.split(".", 1)
        expiry = int(exp_s)
    except (ValueError, AttributeError):
        return False
    if expiry < int(_time.time()):
        return False
    expected = hmac.new(ADMIN_PASSWORD.encode(), f"v2:{expiry}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _new_session_cookie_value() -> str:
    expiry = int(_time.time()) + SESSION_TTL_SECONDS
    sig = hmac.new(ADMIN_PASSWORD.encode(), f"v2:{expiry}".encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{sig}"


def _is_admin_authenticated(request: Request) -> bool:
    if not ADMIN_PASSWORD:
        return not AUTH_REQUIRE_PASSWORD  # no password + fail-closed => deny
    if _session_valid(request):
        return True
    if _legacy_cookie_accepted() and _legacy_cookie_valid(request):
        return True
    return False


def _locked_page() -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Dashboard locked</title></head>"
        "<body style='font-family:system-ui;background:#050814;color:#f1f5f9;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0'>"
        "<div style='max-width:420px;padding:28px;border:1px solid #1e293b;border-radius:16px'>"
        "<h2>\U0001F512 Dashboard locked</h2>"
        "<p style='color:#94a3b8'>No <code>ADMIN_PASSWORD</code> is configured while "
        "<code>AUTH_REQUIRE_PASSWORD=1</code>.</p>"
        "<p style='color:#94a3b8'>Because this bot stores chat messages, the dashboard "
        "refuses to serve data until a password is set. Set <code>ADMIN_PASSWORD</code> "
        "(or disable fail-closed mode) and restart.</p>"
        "</div></body></html>"
    )


# Paths that must stay publicly reachable (public leaderboard + health probes).
# Everything else under /api/ and on the dashboard itself requires admin auth
# when ADMIN_PASSWORD is set.
PUBLIC_PATHS = {
    "/health", "/ping",
    "/login", "/logout",
    "/leaderboard", "/lb",
    "/api/rankings/image",  # embedded in the public leaderboard page
}


def _admin_guard(request: Request):
    """Returns a response (401/redirect) when auth is required and fails, else None."""
    path = request.url.path.rstrip("/") or "/"
    if path in PUBLIC_PATHS:
        return None
    if _auth_locked():
        if request.headers.get("accept", "").startswith("text/html"):
            return HTMLResponse(_locked_page(), status_code=503)
        return JSONResponse(
            {"ok": False, "error": "Dashboard locked: set ADMIN_PASSWORD to enable it."},
            status_code=503,
        )
    if not ADMIN_PASSWORD:
        return None  # explicit open mode
    if _is_admin_authenticated(request):
        return None
    # Public HTML dashboard -> redirect to login; data/API -> 401 JSON
    if request.headers.get("accept", "").startswith("text/html"):
        return RedirectResponse(url="/login", status_code=302)
    return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)


def _cookie_secure(request: Request) -> bool:
    """Whether to set the Secure flag on the admin session cookie.

    ADMIN_COOKIE_SECURE=1/0 overrides explicitly. Otherwise Secure is set
    when the request arrived over HTTPS directly or via X-Forwarded-Proto
    (TLS-terminating proxies such as Render) — the previous scheme-only
    check silently dropped Secure behind such proxies.
    """
    env = os.getenv("ADMIN_COOKIE_SECURE", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    if request.url.scheme == "https":
        return True
    return request.headers.get("x-forwarded-proto", "").strip().lower() == "https"


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
    ),
}

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def _add_security_headers(response, request: Request):
    """Baseline browser hardening headers (endpoints may override)."""
    for key, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(key, value)
    if _cookie_secure(request):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def _origin_is_same_site(request: Request) -> bool:
    """True when Origin/Referer (when present) matches this request's Host.

    Browsers always send Origin on POSTs, and the dashboard's own fetch()
    calls are same-site, so legitimate traffic passes. Non-browser API
    clients send neither header and are allowed through (the session cookie
    is HttpOnly + SameSite=Lax, so a cross-site form post cannot ride it
    without a matching Origin).
    """
    host = request.headers.get("host", "")
    for header in ("origin", "referer"):
        value = request.headers.get(header, "").strip()
        if not value:
            continue
        try:
            parsed = urlparse(value)
        except Exception:
            return False
        if parsed.netloc and host and parsed.netloc != host:
            return False
    return True


def _csrf_guard(request: Request):
    """403 for cross-site state-changing requests carrying the admin cookie."""
    if not ADMIN_PASSWORD or request.method in _SAFE_METHODS:
        return None
    if not _is_admin_authenticated(request):
        return None  # unauthenticated requests are already rejected/redirected
    if not _origin_is_same_site(request):
        return JSONResponse({"ok": False, "error": "Cross-site request rejected"},
                            status_code=403)
    return None


# ─────────────────────────────────────────────────────────────
# HELPER: parse Telegram message links
# ─────────────────────────────────────────────────────────────

def parse_telegram_link(link: str):
    """
    Parse a Telegram message link and return (chat_id, message_id).
    Supports:
      https://t.me/c/1234567890/42       → private supergroup
      https://t.me/groupusername/42      → public group
    Returns (None, None) on failure.
    """
    link = link.strip()
    # Private supergroup: t.me/c/<channel_id>/<msg_id>
    m = re.match(r'https?://t\.me/c/(\d+)/(\d+)', link)
    if m:
        chat_id = int('-100' + m.group(1))
        msg_id  = int(m.group(2))
        return chat_id, msg_id
    # Public group: t.me/<username>/<msg_id>
    m = re.match(r'https?://t\.me/([a-zA-Z]\w+)/(\d+)', link)
    if m:
        username = '@' + m.group(1)
        msg_id   = int(m.group(2))
        return username, msg_id
    return None, None


# ─────────────────────────────────────────────────────────────
# APP SETUP
# ─────────────────────────────────────────────────────────────

def _startup_sync():
    """Blocking startup seeding + bot start. Runs via run_blocking() from
    lifespan so DB/network work never stalls the event loop at boot."""
    env_token = os.environ.get("BOT_TOKEN", "").strip()

    if env_token:
        # On Render: env token present — auto-start the bot unconditionally
        config = db.get_config()
        # Env is the FIRST-BOOT SEED: persist it to the database only when the
        # DB has no value of its own. Once the owner saves via the dashboard,
        # the database is the runtime source of truth — a redeploy must never
        # clobber dashboard-saved settings with a stale env value.
        if not config.get("bot_token", "").strip():
            db.update_config("bot_token", env_token)
        # Sync OWNER_USERNAME from env
        env_owner = os.environ.get("OWNER_USERNAME", "").strip().replace("@", "")
        if env_owner and not config.get("owner_username", "").strip():
            db.update_config("owner_username", env_owner)
        # Sync OWNER_ID (numeric) from env — the tamper-proof owner identity.
        # A username can be released and re-registered by someone else, so the
        # numeric ID is preferred whenever it is configured.
        env_owner_id = os.environ.get("OWNER_ID", "").strip()
        if env_owner_id and not str(config.get("owner_id", "") or "").strip():
            db.update_config("owner_id", env_owner_id)
        # Sync SUPPORT_CHANNEL from env
        env_support = os.environ.get("SUPPORT_CHANNEL", "").strip().replace("@", "")
        if env_support and not config.get("support_channel", "").strip():
            db.update_config("support_channel", env_support)
        db.update_config("is_running", True)
        bot_manager.start_bot()
        db.log_event("[STARTUP] Bot auto-started from ENV token")
    else:
        # Local: reset stale running flag so it doesn’t auto-start with no token
        if db.get_config().get("is_running", False):
            db.update_config("is_running", False)

    # Tic-tac-toe tables (idempotent DDL, off-loop via lifespan).
    try:
        init_db()
    except Exception:
        logger.exception("Tic-tac-toe DB init failed at startup; "
                         "games unavailable until the database is reachable")

    # Mark orphaned sync jobs (e.g. killed mid-run) as interrupted so the
    # dashboard never shows a phantom 'running' job that no worker owns.
    try:
        group_sync.mark_stale_jobs_on_startup()
    except Exception as e:
        logger.error(f"⚠️ Could not mark stale sync jobs: {e}", exc_info=True)

@asynccontextmanager
async def lifespan(application: FastAPI):
    await run_blocking(_startup_sync)
    yield
    await run_blocking(bot_manager.stop_bot)


app = FastAPI(lifespan=lifespan, title="GroupBot Dashboard", version="8.0")


# ─────────────────────────────────────────────────────────────
# BLOCKING-WORK OFFLOAD
# ─────────────────────────────────────────────────────────────
# Every endpoint below is `async def`, but the database layer (psycopg2) and the
# Telegram client are BLOCKING. Calling them on the event loop stalls every
# other request — worst case a bot restart (sleep + up to 15s join) blocks
# /health, which makes Render kill and restart the service in a loop.
from starlette.concurrency import run_in_threadpool


async def run_blocking(fn, *args, **kwargs):
    """Run a blocking (sync) callable off the event loop."""
    return await run_in_threadpool(lambda: fn(*args, **kwargs))


from fastapi.encoders import jsonable_encoder


def _json_response(data, status_code=200):
    """JSONResponse that survives real DB rows.

    psycopg2 returns `datetime` objects for TIMESTAMP columns; plain
    `JSONResponse(content=…)` uses `json.dumps` and raised TypeError
    (500) on /api/users whenever any user row existed. `jsonable_encoder`
    converts datetimes etc. to ISO strings first.
    """
    return JSONResponse(content=jsonable_encoder(data), status_code=status_code)


# Leaderboard image: tiny TTL cache + a render concurrency cap so the public
# endpoint cannot be used to burn CPU unboundedly.
IMAGE_CACHE_TTL_SECONDS = env_int("LEADERBOARD_IMAGE_CACHE_SECONDS", 60)
_IMAGE_CACHE = {}
_image_render_semaphore = asyncio.Semaphore(
    max(1, env_int("LEADERBOARD_IMAGE_MAX_CONCURRENCY", 2))
)

os.makedirs("templates", exist_ok=True)
templates = Jinja2Templates(directory="templates")


def _js_attr_string(value) -> str:
    """JSON string literal safe inside a double-quoted HTML attribute.

    Used as `{{ value|jsattr }}` in inline handlers, e.g.
    onclick="fn({{ gid|jsattr }}, {{ name|jsattr }})". `htmlsafe_json_dumps`
    neutralizes <, >, &, ' (script-context safety); the `"` -> `&quot;`
    pass keeps delimiters from terminating the attribute — browsers decode
    the entities back to `"` before the handler runs, so JS receives the
    exact original string. (The in-template |tojson|replace chain cannot
    do this: autoescaping escapes the replacement text itself.)
    """
    from jinja2.utils import htmlsafe_json_dumps
    from markupsafe import Markup
    # str() first: Markup.replace() would escape the '&' in '&quot;'.
    raw = str(htmlsafe_json_dumps(str(value or "")))
    return Markup(raw.replace('"', "&quot;"))


templates.env.filters["jsattr"] = _js_attr_string


@app.middleware("http")
async def admin_auth_middleware(request: Request, call_next):
    """Require the dashboard password for everything except public paths.

    Public paths: health/ping probes, login, the public leaderboard and its
    image endpoint (the leaderboard page is intentionally public).
    """
    guard = _admin_guard(request)
    if guard is not None:
        return _add_security_headers(guard, request)
    csrf = _csrf_guard(request)
    if csrf is not None:
        return _add_security_headers(csrf, request)
    response = await call_next(request)
    # Transparent upgrade inside the migration window: a *valid* legacy
    # cookie is exchanged for a signed, expiring session exactly once.
    # (Previously any admin_auth cookie — even garbage, even on public
    # paths like /health — was exchanged for a valid session.)
    if ADMIN_PASSWORD and request.cookies.get("admin_auth"):
        if _legacy_cookie_accepted() and _legacy_cookie_valid(request) \
                and not _session_valid(request):
            response.set_cookie(
                SESSION_COOKIE, _new_session_cookie_value(),
                httponly=True, max_age=SESSION_TTL_SECONDS, samesite="lax",
                secure=_cookie_secure(request),
            )
            response.delete_cookie("admin_auth")
        elif not _legacy_cookie_accepted():
            # Migration over: actively clear the dead credential.
            response.delete_cookie("admin_auth")
    return _add_security_headers(response, request)


# ─────────────────────────────────────────────────────────────
# HEALTH / PING — Required by Render, prevents 405 on health checks
# ─────────────────────────────────────────────────────────────

def _db_alive_sync():
    """Blocking DB probe (threadpool only): SELECT 1 on a borrowed conn."""
    try:
        if not db._check_conn():
            return False
        c = db.conn.execute("SELECT 1")
        if hasattr(c, "fetchone"):
            c.fetchone()
        db.conn.rollback()
        return True
    except Exception:
        return False
    finally:
        try:
            db.release_conn()
        except Exception:
            pass


@app.get("/health")
async def health_check():
    # Touch the database so a keep-alive ping keeps the database (e.g. Neon)
    # awake even when the bot has no message traffic.
    db_alive = await run_blocking(_db_alive_sync)
    if not db_alive:
        # Never report "ok" for a dead database: platform healthchecks
        # (Render, Docker HEALTHCHECK) must be able to see the outage.
        return JSONResponse(
            {"status": "unavailable", "database": "unavailable"}, status_code=503)
    return {"status": "ok", "database": "connected"}

@app.get("/ping")
async def ping():
    return {"pong": True}


# ─────────────────────────────────────────────────────────────
# ADMIN LOGIN PROTECTION
# ─────────────────────────────────────────────────────────────

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if _auth_locked():
        return HTMLResponse(_locked_page(), status_code=503)
    if not ADMIN_PASSWORD:
        return RedirectResponse(url="/", status_code=302)
    if _is_admin_authenticated(request):
        return RedirectResponse(url="/", status_code=302)
    html = """
    <!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>Admin Login</title>
    <style>body{font-family:system-ui;background:#050814;color:#f1f5f9;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
    .card{background:rgba(15,20,40,0.9);border:1px solid rgba(255,255,255,0.07);border-radius:20px;padding:32px;max-width:380px;width:90%;box-shadow:0 8px 32px rgba(0,0,0,0.4)}
    h2{margin:0 0 12px} p{color:#64748b;font-size:0.88rem;margin:0 0 18px}
    input{width:100%;padding:11px 15px;background:rgba(0,0,0,0.4);border:1px solid rgba(255,255,255,0.07);border-radius:11px;color:#f1f5f9;font-size:0.92rem;box-sizing:border-box}
    button{margin-top:14px;width:100%;padding:11px;background:linear-gradient(135deg,#6366f1,#818cf8);border:none;border-radius:11px;color:#fff;font-weight:600;cursor:pointer}
    .err{color:#fb7185;font-size:0.85rem;margin-top:10px;display:none}</style>
    </head><body><div class="card">
    <h2>🔒 Admin Login</h2><p>Enter dashboard password to continue</p>
    <form method="POST" action="/login"><input type="password" name="password" placeholder="Password" required autofocus><button type="submit">Login</button></form>
    <div id="e" class="err"></div><script>const p=new URLSearchParams(location.search);if(p.get('error')){document.getElementById('e').textContent='❌ Wrong password';document.getElementById('e').style.display='block'}</script>
    </div></body></html>
    """
    return HTMLResponse(html)

# ── Login brute-force protection (per client IP, sliding window) ──
_LOGIN_MAX_ATTEMPTS = 5
_LOGIN_WINDOW_SECONDS = 300
_login_attempts = {}
_login_lock = threading.Lock()


def _trusted_proxy_count() -> int:
    try:
        return max(0, int(os.getenv("TRUSTED_PROXY_COUNT", "0").strip() or "0"))
    except ValueError:
        return 0


def _client_ip(request: Request) -> str:
    """Best-effort real client IP for login throttling.

    X-Forwarded-For is honored only when TRUSTED_PROXY_COUNT > 0 (the
    number of trusted proxy hops in front of this app — 1 on Render): the
    entry that many hops back is used, so client-supplied spoofed entries
    prepended to the header are ignored. Without trusted proxies the
    header is attacker-controlled and ignored entirely (previously the
    first entry was trusted unconditionally, letting attackers reset
    their throttle bucket per request).
    """
    peer = request.client.host if request.client else ""
    hops = _trusted_proxy_count()
    if hops > 0:
        fwd = [p.strip() for p in
               request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        chain = fwd + ([peer] if peer else [])
        if chain:
            return chain[max(0, len(chain) - 1 - hops)]
    return peer or "unknown"


def _login_throttled(ip: str) -> bool:
    now = _time.time()
    with _login_lock:
        attempts = [t for t in _login_attempts.get(ip, []) if now - t < _LOGIN_WINDOW_SECONDS]
        _login_attempts[ip] = attempts
        return len(attempts) >= _LOGIN_MAX_ATTEMPTS


def _record_login_failure(ip: str):
    with _login_lock:
        _login_attempts.setdefault(ip, []).append(_time.time())
        if len(_login_attempts) > 10000:  # bound memory: prune stale, then oldest
            cutoff = _time.time() - _LOGIN_WINDOW_SECONDS
            for k in [k for k, v in _login_attempts.items() if not v or v[-1] < cutoff]:
                _login_attempts.pop(k, None)
            while len(_login_attempts) > 10000:
                _login_attempts.pop(next(iter(_login_attempts)), None)


@app.post("/login")
async def login_action(request: Request, password: str = Form("")):
    if _auth_locked():
        return HTMLResponse(_locked_page(), status_code=503)
    if not ADMIN_PASSWORD:
        return RedirectResponse(url="/", status_code=302)

    ip = _client_ip(request)
    if _login_throttled(ip):
        return RedirectResponse(url="/login?error=throttled", status_code=303)

    if hmac.compare_digest(password, ADMIN_PASSWORD):
        with _login_lock:
            _login_attempts.pop(ip, None)
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            SESSION_COOKIE, _new_session_cookie_value(),
            httponly=True, max_age=SESSION_TTL_SECONDS, samesite="lax",
            secure=_cookie_secure(request),
        )
        resp.delete_cookie("admin_auth")
        return resp

    _record_login_failure(ip)
    return RedirectResponse(url="/login?error=1", status_code=303)

@app.post("/logout")
async def logout():
    # POST-only: a GET that mutates state is a CSRF/logout-CSRF vector
    # (any site could log the admin out with an <img> tag).
    resp = RedirectResponse(url="/login", status_code=302)
    resp.delete_cookie(SESSION_COOKIE)
    resp.delete_cookie("admin_auth")
    return resp


# ─────────────────────────────────────────────────────────────
# PUBLIC LEADERBOARD (no auth — for Telegram View complete button)
# ─────────────────────────────────────────────────────────────

@app.get("/leaderboard", response_class=HTMLResponse)
@app.get("/lb", response_class=HTMLResponse)
async def leaderboard_public(request: Request, chat_id: Optional[str] = None, mode: str = "overall", offset: int = 0, limit: int = 10):
    mode = (mode or "overall").strip().lower()
    if mode not in ("overall", "today", "week"):
        mode = "overall"
    limit = max(1, min(50, limit))
    offset = max(0, offset)
    groups = await run_blocking(db.get_all_groups)
    # No chat_id -> show group picker
    if not chat_id:
        page_html = """
        <!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Leaderboard — Pick a Group</title>
        <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;600&display=swap" rel="stylesheet">
        <style>body{font-family:'Outfit',sans-serif;background:#050814;color:#f1f5f9;padding:24px} .card{background:rgba(15,20,40,0.8);border:1px solid rgba(255,255,255,0.07);border-radius:20px;padding:24px;max-width:600px;margin:0 auto} a{color:#818cf8;text-decoration:none} .g{padding:12px;border-bottom:1px solid rgba(255,255,255,0.05);display:flex;justify-content:space-between}</style>
        </head><body><div class="card"><h2>🏆 Leaderboard</h2><p style="color:#64748b;margin:8px 0 16px;">Pick a group to view its public leaderboard (no login required)</p>
        """
        for gid, g in groups.items():
            name = g.get("name") or "Unknown Group"
            # Escape everything interpolated into raw HTML (group names are user-controlled)
            safe_name = html.escape(str(name))
            safe_gid = html.escape(str(gid), quote=True)
            page_html += f'<div class="g"><span>{safe_name} <code>{safe_gid}</code></span><a href="/leaderboard?chat_id={safe_gid}&mode=overall">View →</a></div>'
        if not groups:
            page_html += '<p style="color:#64748b;">No groups yet</p>'
        page_html += '</div></body></html>'
        return HTMLResponse(page_html)
    # Fetch data for given chat_id
    try:
        ref_key = None
        if mode != "overall":
            try:
                from chat_activity import get_today, get_week_start
                ref_key = get_today() if mode == "today" else get_week_start()
            except Exception:
                ref_key = None
        entries = await run_blocking(db.get_chat_rankings, chat_id, mode=mode, ref_key=ref_key, limit=limit, offset=offset)
        total = await run_blocking(db.get_chat_total_messages, chat_id, mode=mode, ref_key=ref_key)
        total_users = await run_blocking(db.count_chat_rankings, chat_id, mode=mode, ref_key=ref_key)
        g = await run_blocking(db.get_group, chat_id)
        group_name = g.get("name", "") if g else ""
        max_msg = max((e.get("total_messages", 0) for e in entries), default=0) or 1
        # Only offer the image when there is data to render — otherwise the
        # image endpoint 404s and the page shows a broken image.
        image_url = f"/api/rankings/image?chat_id={chat_id}&mode={mode}" if entries else None
        context = {
            "request": request,
            "chat_id": chat_id,
            "mode": mode,
            "entries": entries,
            "total": total,
            "total_users": total_users,
            "group_name": group_name,
            "max_msg": max_msg,
            "offset": offset,
            "limit": limit,
            "image_url": image_url,
        }
        return templates.TemplateResponse(request=request, name="leaderboard.html", context=context)
    except Exception as e:
        return HTMLResponse(f"<h1>Could not load leaderboard</h1><p>{html.escape(friendly_error(e))}</p>", status_code=500)


# ─────────────────────────────────────────────────────────────
# MAIN DASHBOARD
# ─────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, search: Optional[str] = None):
    # Admin protection
    if ADMIN_PASSWORD and not _is_admin_authenticated(request):
        return RedirectResponse(url="/login", status_code=302)
    config = await run_blocking(db.get_config)
    stats  = await run_blocking(db.get_all_stats)

    if search:
        users, groups = await run_blocking(db.search_items, search)
    else:
        users  = await run_blocking(db.get_all_users)
        groups = await run_blocking(db.get_all_groups)

    # Ranking anti-spam live config (DB overrides env)
    try:
        from chat_activity import get_rank_spam_config
        rank_spam_config = await run_blocking(get_rank_spam_config)
    except Exception:
        rank_spam_config = {"max": 4, "window": 4.0, "cooldown": 600}

    context = {
        "request":        request,
        "config":         config,
        "tracking_config": await run_blocking(db.get_tracking_config),
        "rank_spam_config": rank_spam_config,
        "stats":          stats,
        "users":          users,
        "groups":         groups,
        "search_query":   search,
        "logs":           await run_blocking(db.get_recent_logs, 50),
        "warnings_board": await run_blocking(db.get_warnings_leaderboard),
    }
    return templates.TemplateResponse(request=request, name="dashboard.html", context=context)


# ─────────────────────────────────────────────────────────────
# API — LIVE STATS
# ─────────────────────────────────────────────────────────────

@app.get("/api/stats")
async def api_stats():
    try:
        stats  = await run_blocking(db.get_all_stats)
        config = await run_blocking(db.get_config)
        stats["is_running"] = config.get("is_running", False)
        stats["bot_alive"]  = False
        if bot_manager.bot and bot_manager.thread and bot_manager.thread.is_alive():
            stats["bot_alive"] = True
        return stats
    except Exception as e:
        return {"error": friendly_error(e)}


@app.get("/api/logs")
async def api_logs(limit: int = 50):
    return await run_blocking(db.get_recent_logs, limit)


@app.get("/api/groups")
async def api_groups():
    return await run_blocking(db.get_all_groups)


@app.get("/api/users")
async def api_users():
    return _json_response(await run_blocking(db.get_all_users))


@app.get("/api/warnings")
async def api_warnings():
    return _json_response(await run_blocking(db.get_warnings_leaderboard))



# ─────────────────────────────────────────────────────────────
# API — BOT TOGGLE
# ─────────────────────────────────────────────────────────────

@app.get("/api/toggle")
async def toggle_bot_get():
    """GET is a safe read-only probe.

    The auth cookie is SameSite=Lax, so a top-level GET fired by a link or
    prefetcher is sent WITH credentials — making `GET /api/toggle` an
    effective cross-site POST that could start/stop the bot. State changes
    now happen only via POST.
    """
    return JSONResponse({"ok": False, "error": "Use POST /api/toggle to start/stop the bot."},
                        status_code=405)

@app.post("/api/toggle")
async def toggle_bot():
    config     = await run_blocking(db.get_config)
    new_status = not config.get("is_running", False)
    await run_blocking(db.update_config, "is_running", new_status)

    if new_status:
        await run_blocking(bot_manager.start_bot)
        await run_blocking(db.log_event, "🚀 Bot launched via dashboard")
    else:
        await run_blocking(bot_manager.stop_bot)
        await run_blocking(db.log_event, "🛑 Bot stopped via dashboard")

    return RedirectResponse(url="/", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — SETTINGS
# ─────────────────────────────────────────────────────────────

@app.post("/api/settings")
async def update_settings(
    bot_token:        str = Form(""),
    owner_username:   str = Form(""),
    support_channel:  str = Form(""),
):
    owner_username   = owner_username.strip().replace("@", "")
    support_channel  = support_channel.strip().replace("@", "")
    token            = bot_token.strip()

    if token:
        await run_blocking(db.update_config, "bot_token", token)
    if owner_username:
        await run_blocking(db.update_config, "owner_username", owner_username)
    if support_channel is not None:
        await run_blocking(db.update_config, "support_channel", support_channel)

    await run_blocking(db.log_event, f"⚙️ Config updated: owner={owner_username} support={support_channel}")

    config = await run_blocking(db.get_config)
    if config.get("is_running", False):
        await run_blocking(bot_manager.restart_bot)

    return RedirectResponse(url="/?success=SettingsSaved", status_code=303)

@app.post("/api/settings_alerts")
async def update_settings_alerts(
    msg_after_ban: str = Form(""),
    msg_after_kick: str = Form(""),
    msg_after_mute: str = Form(""),
    msg_not_admin: str = Form(""),
):
    if msg_after_ban:
        await run_blocking(db.update_config, "msg_after_ban", msg_after_ban.strip())
    if msg_after_kick:
        await run_blocking(db.update_config, "msg_after_kick", msg_after_kick.strip())
    if msg_after_mute:
        await run_blocking(db.update_config, "msg_after_mute", msg_after_mute.strip())
    if msg_not_admin:
        await run_blocking(db.update_config, "msg_not_admin", msg_not_admin.strip())
        
    await run_blocking(db.log_event, "⚙️ Custom moderation alerts updated")
    
    # Reload bot handlers with new config implicitly (since db.get_config is called on demand in bot_handlers, or if not we should restart. Wait, config is fetched inside handlers so we don't necessarily need to restart. But it's safer to restart to apply it globally immediately if cached, but there's no cache. Let's not restart bot for message changes to avoid disruption, though we could just to be safe. We'll leave it without restart since the bot queries db live.)
    return RedirectResponse(url="/?success=AlertsSaved", status_code=303)

# ─────────────────────────────────────────────────────────────
# API — BROADCAST
# ─────────────────────────────────────────────────────────────

@app.post("/api/broadcast")
async def broadcast(
    message: str = Form(""),
    target: str = Form("groups"),
):
    if not bot_manager.bot:
        return RedirectResponse(url="/?error=BotNotRunning", status_code=303)

    text = (message or "").strip()
    if not text:
        return RedirectResponse(url="/?error=BroadcastEmpty", status_code=303)

    try:
        loader = db.get_all_users if target == "users" else db.get_all_groups
        targets = list((await run_blocking(loader)).keys())
    except Exception:
        logger.exception(f"Broadcast: could not load {target} list")
        return RedirectResponse(url="/?error=BroadcastFailed", status_code=303)

    # The form promises HTML (<b>, <i>, <code>, <a>): send it as HTML
    # first, and only fall back to escaped plain text when Telegram
    # rejects the markup. Both variants respect Telegram's 4096-char
    # message limit — an over-long broadcast previously failed for
    # EVERY recipient and looked like nothing happened.
    html_text = f"📢 <b>BROADCAST</b>\n\n{text}"[:4096]
    plain_text = f"📢 BROADCAST\n\n{html.escape(text)}"[:4096]

    async def _deliver(chat_id):
        """Send to one chat: HTML first, escaped fallback, one 429 retry."""
        for body in (html_text, plain_text):
            try:
                await run_blocking(bot_manager.bot.send_message, chat_id, body, parse_mode="HTML")
                return True
            except Exception as e:
                wait = telegram_retry_after(e)
                if wait is not None:
                    await asyncio.sleep(min(wait, 60))
                    try:
                        await run_blocking(bot_manager.bot.send_message, chat_id, body, parse_mode="HTML")
                        return True
                    except Exception:
                        pass
        return False

    sent = failed = 0
    for tid in targets:
        try:
            chat_id = int(tid)
        except (TypeError, ValueError):
            failed += 1
            continue
        if await _deliver(chat_id):
            sent += 1
        else:
            failed += 1
        await asyncio.sleep(0.05)  # stay under Telegram's ~30 msg/s bot limit

    await run_blocking(db.log_event, f"📢 Broadcast sent to {sent}/{len(targets)} {target} ({failed} failed)")
    return RedirectResponse(url=f"/?success=BroadcastSentTo{sent}", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — GROUP SCANNER
# ─────────────────────────────────────────────────────────────

@app.post("/api/scan_group")
async def scan_group(group_id: str = Form("")):
    if not bot_manager.bot:
        return RedirectResponse(url="/?error=BotNotRunning", status_code=303)
    try:
        raw_id = group_id.strip()
        # Support username resolve
        if raw_id.startswith("@") or not raw_id.replace("-", "").isdigit():
            chat = await run_blocking(bot_manager.bot.get_chat, raw_id)
            chat_id = chat.id
        else:
            chat_id = int(raw_id)
            chat = await run_blocking(bot_manager.bot.get_chat, chat_id)

        member_count = await run_blocking(bot_manager.bot.get_chat_member_count, chat_id)
        bot_me       = await run_blocking(bot_manager.bot.get_me)
        bot_member   = await run_blocking(bot_manager.bot.get_chat_member, chat_id, bot_me.id)

        await run_blocking(db.ensure_group, chat_id, name=getattr(chat, 'title', 'Unknown'))
        await run_blocking(db.update_group_setting, chat_id, 'member_count', member_count)

        info = (f"Title: {chat.title} | Type: {chat.type} | "
                f"Members: {member_count} | Bot Status: {bot_member.status}")
        await run_blocking(db.log_event, f"🔍 Scanned: {chat.title} ({chat_id}) — {member_count} members")
        return RedirectResponse(url=f"/?success=ScanComplete:_{info.replace(' ', '_')}", status_code=303)
    except Exception as e:
        friendly_error(e)  # Log details without exposing them in the redirect.
        return RedirectResponse(url="/?error=ScanFailed", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — MESSAGE LINK CONTROL (delete / pin / unpin)
# ─────────────────────────────────────────────────────────────

@app.post("/api/message_action")
async def message_action_api(
    message_link: str = Form(""),
    action:       str = Form(""),
):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot is not running"}, status_code=400)

    chat_id, msg_id = parse_telegram_link(message_link.strip())
    if chat_id is None:
        return JSONResponse({"ok": False, "error": "Invalid message link. Use https://t.me/c/... or https://t.me/username/..."}, status_code=400)

    try:
        if action == "delete":
            await run_blocking(bot_manager.bot.delete_message, chat_id, msg_id)
            label = "deleted"
        elif action == "pin":
            await run_blocking(bot_manager.bot.pin_chat_message, chat_id, msg_id)
            label = "pinned"
        elif action == "unpin":
            await run_blocking(bot_manager.bot.unpin_chat_message, chat_id, msg_id)
            label = "unpinned"
        else:
            return JSONResponse({"ok": False, "error": "Invalid action. Use delete/pin/unpin"}, status_code=400)

        await run_blocking(db.log_event, f"🔗 Remote {label}: {message_link}")
        return JSONResponse({"ok": True, "action": label})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


# ─────────────────────────────────────────────────────────────
# API — ANTISPAM TOGGLE PER GROUP (from website)
# ─────────────────────────────────────────────────────────────

@app.post("/api/antispam_toggle")
async def antispam_toggle_group(chat_id: str = Form("")):
    group = await run_blocking(db.get_group, chat_id.strip())
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    # Ensure it's treated as 1/0 for integer columns
    current = group.get("antispam", 0)
    new_status = 1 if not current else 0
    await run_blocking(db.update_group_setting, chat_id.strip(), "antispam", new_status)
    await run_blocking(db.log_event, f"🛡️ Antispam toggled {'ON' if new_status else 'OFF'} for group {chat_id} via dashboard")
    return JSONResponse({"ok": True, "antispam": bool(new_status)})


# ─────────────────────────────────────────────────────────────
# API — SEND MESSAGE TO A SPECIFIC GROUP
# ─────────────────────────────────────────────────────────────

@app.post("/api/group_message")
async def group_message(
    chat_id: str = Form(""),
    message: str = Form(""),
):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot is not running"}, status_code=400)
    if not chat_id.strip() or not message.strip():
        return JSONResponse({"ok": False, "error": "chat_id and message are required"}, status_code=400)
    try:
        await run_blocking(bot_manager.bot.send_message, int(chat_id.strip()), html.escape(message.strip()), parse_mode="HTML")
        await run_blocking(db.log_event, f"📨 Direct message sent to group {chat_id}")
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


# ─────────────────────────────────────────────────────────────
# API — INTELLIGENCE SYNC
# ─────────────────────────────────────────────────────────────

@app.post("/api/sync_data")
async def sync_data():
    """Queue a per-group sync job for every registered group.

    Reuses the high-speed per-group sync engine (group_sync) so each group
    gets a persisted job row in sync_jobs — status, progress and duplicate
    prevention all live there. Any group that already has a pending/running
    job is skipped, not queued twice.
    """
    if not bot_manager.bot:
        return RedirectResponse(url="/?error=BotNotRunning", status_code=303)
    try:
        groups = list((await run_blocking(db.get_all_groups)).keys())
    except Exception as e:
        friendly_error(e)  # Log details without exposing them in the redirect.
        return RedirectResponse(url="/?error=SyncFailed", status_code=303)
    queued = 0
    already = 0
    failures = []
    for gid in groups:
        try:
            job_id, msg = await run_blocking(group_sync.start_sync_job, str(gid), reason="bulk", bot=bot_manager.bot)
            if job_id is None:
                failures.append(str(gid))
            elif "already exists" in msg:
                already += 1
            else:
                queued += 1
        except Exception as e:
            failures.append(str(gid))
            await run_blocking(db.log_event, f"⚠️ Bulk sync failed ({gid}): {str(e)[:80]}")
    await run_blocking(db.log_event, f"🧠 Bulk sync queued — {queued} group(s), {already} already running, {len(failures)} failed")
    if failures and queued == 0:
        return RedirectResponse(url="/?error=SyncFailed:SomeGroupsFailedToQueue", status_code=303)
    return RedirectResponse(url="/?success=BulkSyncStarted", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — MANUAL ADD
# ─────────────────────────────────────────────────────────────

@app.post("/api/manual_add")
async def manual_add(
    type: str = Form(""),
    id:   str = Form(""),
    name: str = Form(""),
):
    try:
        int(id.strip())
    except ValueError:
        return RedirectResponse(url="/?error=InvalidIDFormat", status_code=303)

    try:
        if type == "user":
            await run_blocking(db.ensure_user, id.strip(), name=name or "Unknown")
            await run_blocking(db.log_event, f"➕ Manually added user {id} ({name})")
        elif type == "group":
            await run_blocking(db.ensure_group, id.strip(), name=name or "Unknown Group")
            await run_blocking(db.log_event, f"➕ Manually added group {id} ({name})")
        else:
            return RedirectResponse(url="/?error=InvalidType", status_code=303)
        return RedirectResponse(url="/?success=AddedManually", status_code=303)
    except Exception as e:
        friendly_error(e)  # Log details without exposing them in the redirect.
        return RedirectResponse(url="/?error=AddFailed", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — DELETE ENTRY
# ─────────────────────────────────────────────────────────────

@app.post("/api/delete_entry")
async def delete_entry(
    type: str = Form(""),
    id:   str = Form(""),
):
    try:
        if type == "user":
            await run_blocking(db.delete_user, id)
            await run_blocking(db.log_event, f"🗑️ Deleted user {id}")
        elif type == "group":
            await run_blocking(db.delete_group, id)
            await run_blocking(db.log_event, f"🗑️ Deleted group {id}")
        return RedirectResponse(url="/?success=DeletedSuccessfully", status_code=303)
    except Exception as e:
        friendly_error(e)  # Log details without exposing them in the redirect.
        return RedirectResponse(url="/?error=DeleteFailed", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — RESET WARNINGS
# ─────────────────────────────────────────────────────────────

@app.post("/api/reset_warnings")
async def reset_warnings(user_id: str = Form("")):
    try:
        await run_blocking(db.warn_reset_user, user_id.strip())
        await run_blocking(db.log_event, f"🔄 Warnings reset for user {user_id}")
        return RedirectResponse(url="/?success=WarningsReset", status_code=303)
    except Exception as e:
        friendly_error(e)  # Log details without exposing them in the redirect.
        return RedirectResponse(url="/?error=ResetFailed", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — CLEAR LOGS
# ─────────────────────────────────────────────────────────────

@app.post("/api/clear_logs")
async def clear_logs():
    await run_blocking(db.clear_logs)
    await run_blocking(db.log_event, "🧹 Logs cleared by admin")
    return RedirectResponse(url="/?success=LogsCleared", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — REMOTE USER ACTION (ban/kick/mute/unmute/warn/promote/demote/gban/ungban/rep)
# ─────────────────────────────────────────────────────────────

@app.post("/api/remote_action")
async def remote_action(
    group_id:  str = Form(""),
    user_id:   str = Form(""),
    target_id: str = Form(""),
    action:    str = Form(""),
):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)

    # Support both user_id (dashboard selector) and target_id (user registry forms)
    raw_uid = user_id.strip() or target_id.strip()
    try:
        target_id_val = int(raw_uid)
        chat_id = int(group_id.strip()) if group_id.strip() else 0
        if action not in ("gban", "ungban", "repup", "repdown") and chat_id == 0:
            return JSONResponse({"ok": False, "error": "Group ID required"}, status_code=400)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Invalid IDs"}, status_code=400)

    try:
        if action == "ban":
            await run_blocking(bot_manager.bot.ban_chat_member, chat_id, target_id_val)
            label = "banned"
            await run_blocking(db.log_event, f"🔨 Remote ban: user {target_id_val} in group {chat_id}")
        elif action == "unban":
            await run_blocking(bot_manager.bot.unban_chat_member, chat_id, target_id_val, only_if_banned=True)
            label = "unbanned"
            await run_blocking(db.log_event, f"🕊️ Remote unban: user {target_id_val} in group {chat_id}")
        elif action == "kick":
            await run_blocking(bot_manager.bot.ban_chat_member, chat_id, target_id_val)
            await run_blocking(bot_manager.bot.unban_chat_member, chat_id, target_id_val)
            label = "kicked"
            await run_blocking(db.log_event, f"👢 Remote kick: user {target_id_val} in group {chat_id}")
        elif action == "mute":
            await run_blocking(bot_manager.bot.restrict_chat_member, 
                chat_id, target_id_val,
                permissions=tg_types.ChatPermissions(can_send_messages=False)
            )
            label = "muted"
            await run_blocking(db.log_event, f"🔇 Remote mute: user {target_id_val} in group {chat_id}")
        elif action == "unmute":
            await run_blocking(bot_manager.bot.restrict_chat_member, 
                chat_id, target_id_val,
                permissions=tg_types.ChatPermissions(
                    can_send_messages=True, can_send_audios=True, can_send_documents=True,
                    can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                    can_send_voice_notes=True, can_send_polls=True,
                    can_send_other_messages=True, can_add_web_page_previews=True,
                )
            )
            label = "unmuted"
            await run_blocking(db.log_event, f"🔊 Remote unmute: user {target_id_val} in group {chat_id}")
        elif action == "warn":
            group = await run_blocking(db.get_group, chat_id) or {}
            limit = int(group.get("max_warnings", 3) or 3)
            warn_time = int(group.get("warn_time", 0) or 0)
            warnings = await run_blocking(db.warn_add, chat_id, target_id_val, "Remote dashboard warn", None, warn_time)
            label = f"warned ({warnings}/{limit})"
            if warnings >= limit:
                await run_blocking(bot_manager.bot.ban_chat_member, chat_id, target_id_val)
                # Punishment happened in THIS group — clear only this group's
                # warnings (the user's other groups keep their history).
                await run_blocking(db.warn_reset_chat, chat_id, target_id_val)
                label = f"banned ({limit} warnings)"
            await run_blocking(db.log_event, f"⚠️ Remote warn: user {target_id_val} in group {chat_id}")
        elif action == "promote":
            await run_blocking(bot_manager.bot.promote_chat_member, chat_id, target_id_val,
                can_change_info=True, can_post_messages=True, can_edit_messages=True,
                can_delete_messages=True, can_invite_users=True, can_restrict_members=True,
                can_pin_messages=True, can_promote_members=False)
            label = "promoted to admin"
            await run_blocking(db.log_event, f"⏫ Remote promote: user {target_id_val} in group {chat_id}")
        elif action == "demote":
            await run_blocking(bot_manager.bot.promote_chat_member, chat_id, target_id_val,
                can_change_info=False, can_post_messages=False, can_edit_messages=False,
                can_delete_messages=False, can_invite_users=False, can_restrict_members=False,
                can_pin_messages=False, can_promote_members=False)
            label = "demoted from admin"
            await run_blocking(db.log_event, f"⏬ Remote demote: user {target_id_val} in group {chat_id}")
        elif action == "gban":
            await run_blocking(db.global_ban_user, target_id_val, reason="Global banned via Dashboard")
            label = "global banned across all tracked groups"
            await run_blocking(db.log_event, f"🔨 Global Ban: user {target_id_val}")
        elif action == "ungban":
            await run_blocking(db.global_unban_user, target_id_val)
            label = "global unbanned"
            await run_blocking(db.log_event, f"🕊️ Global Unban: user {target_id_val}")
        elif action == "repup":
            rep = await run_blocking(db.update_reputation, target_id_val, 1)
            label = f"reputation increased to {rep}"
            await run_blocking(db.log_event, f"⭐ Reputation (+1): user {target_id_val}")
        elif action == "repdown":
            rep = await run_blocking(db.update_reputation, target_id_val, -1)
            label = f"reputation decreased to {rep}"
            await run_blocking(db.log_event, f"📉 Reputation (-1): user {target_id_val}")
        else:
            return JSONResponse({"ok": False, "error": "Invalid action"}, status_code=400)

        return JSONResponse({"ok": True, "action": label})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


# ─────────────────────────────────────────────────────────────
# API — ANTI-LINK TOGGLE
# ─────────────────────────────────────────────────────────────

@app.post("/api/antilink_toggle")
async def antilink_toggle_group(chat_id: str = Form("")):
    group = await run_blocking(db.get_group, chat_id.strip())
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    current = group.get("antispam_auto_delete_links", 0)
    new_status = 1 if not current else 0
    await run_blocking(db.update_group_setting, chat_id.strip(), "antispam_auto_delete_links", new_status)
    await run_blocking(db.log_event, f"🛡️ Anti-Link toggled {'ON' if new_status else 'OFF'} for group {chat_id} via dashboard")
    return JSONResponse({"ok": True, "antilink": bool(new_status)})


# ─────────────────────────────────────────────────────────────
# API — KEYWORD ALERT TOGGLE & WORDS
# ─────────────────────────────────────────────────────────────

@app.post("/api/keyword_alert/toggle")
async def keyword_alert_toggle(chat_id: str = Form("")):
    group = await run_blocking(db.get_group, chat_id.strip())
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    current = group.get("keyword_alert", 0)
    new_status = 1 if not current else 0
    await run_blocking(db.update_group_setting, chat_id.strip(), "keyword_alert", new_status)
    await run_blocking(db.log_event, f"🚨 Keyword Alert toggled {'ON' if new_status else 'OFF'} for group {chat_id} via dashboard")
    return JSONResponse({"ok": True, "keyword_alert": bool(new_status)})


@app.post("/api/keyword_alert/words")
async def keyword_alert_words(chat_id: str = Form(""), words: str = Form("")):
    group = await run_blocking(db.get_group, chat_id.strip())
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    clean = ",".join([w.strip() for w in words.split(",") if w.strip()][:20])
    if not clean:
        return JSONResponse({"ok": False, "error": "No valid keywords"}, status_code=400)
    await run_blocking(db.update_group_setting, chat_id.strip(), "keyword_alert_words", clean)
    await run_blocking(db.log_event, f"🚨 Keyword Alert words updated for {chat_id}: {clean}")
    return JSONResponse({"ok": True, "words": clean})


# ─────────────────────────────────────────────────────────────
# API — GRANULAR LOCKS TOGGLE
# ─────────────────────────────────────────────────────────────

@app.post("/api/lock/toggle")
async def lock_toggle(chat_id: str = Form(""), lock_type: str = Form("")):
    valid = {"lock_sticker","lock_animation","lock_media","lock_url","lock_forward","lock_inline","lock_poll","lock_game","lock_chat_off"}
    if lock_type not in valid:
        return JSONResponse({"ok": False, "error": "Invalid lock type"}, status_code=400)
    group = await run_blocking(db.get_group, chat_id.strip())
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    current = group.get(lock_type, 0)
    new_status = 1 if not current else 0
    await run_blocking(db.update_group_setting, chat_id.strip(), lock_type, new_status)
    await run_blocking(db.log_event, f"🔒 {lock_type} toggled {'ON' if new_status else 'OFF'} for {chat_id} via dashboard")
    return JSONResponse({"ok": True, lock_type: bool(new_status), "value": bool(new_status)})


@app.get("/api/lock/status")
async def lock_status(chat_id: str):
    group = await run_blocking(db.get_group, chat_id.strip())
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    locks = {k: bool(group.get(k, 0)) for k in ["lock_sticker","lock_animation","lock_media","lock_url","lock_forward","lock_inline","lock_poll","lock_game","lock_chat_off","tictactoe"]}
    return JSONResponse({"ok": True, "locks": locks})


# ─────────────────────────────────────────────────────────────
# API — ACTIVE MODERATION LIST & REVOCATION (Unmute/Unban)
# ─────────────────────────────────────────────────────────────

@app.get("/api/active_moderation")
async def active_moderation():
    mutes = await run_blocking(db.get_all_active_mutes)
    bans = await run_blocking(db.get_all_active_bans)
    return _json_response({"mutes": mutes, "bans": bans})


@app.post("/api/unmute")
async def unmute_user_api(chat_id: str = Form(""), user_id: str = Form("")):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        cid = int(chat_id.strip())
        uid = int(user_id.strip())
        await run_blocking(bot_manager.bot.restrict_chat_member, 
            cid, uid,
            permissions=tg_types.ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True,
                can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True,
                can_send_other_messages=True, can_add_web_page_previews=True
            )
        )
        await run_blocking(db.unmute_user, cid, uid)
        await run_blocking(db.log_event, f"🔊 Remotely unmuted user {uid} in group {cid} via dashboard")
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


@app.post("/api/unban")
async def unban_user_api(chat_id: str = Form(""), user_id: str = Form("")):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        cid = int(chat_id.strip())
        uid = int(user_id.strip())
        await run_blocking(bot_manager.bot.unban_chat_member, cid, uid)
        await run_blocking(db.unban_user, cid, uid)
        await run_blocking(db.log_event, f"🕊️ Remotely unbanned user {uid} in group {cid} via dashboard")
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


# ─────────────────────────────────────────────────────────────
# API — FILTERS & BAD WORDS MANAGEMENT
# ─────────────────────────────────────────────────────────────

@app.post("/api/add_bad_word")
async def add_bad_word_api(chat_id: str = Form(""), word: str = Form("")):
    cid = chat_id.strip()
    w = word.strip().lower()
    if not cid or not w:
        return JSONResponse({"ok": False, "error": "chat_id and word are required"}, status_code=400)
    group = await run_blocking(db.get_group, cid)
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    bad_words = group.get("bad_words", [])
    if w not in bad_words:
        bad_words.append(w)
        await run_blocking(db.update_group_setting, cid, "bad_words", bad_words)
        await run_blocking(db.log_event, f"🤬 Added bad word '{w}' to group {cid} via dashboard")
    return JSONResponse({"ok": True, "bad_words": bad_words})


@app.post("/api/delete_bad_word")
async def delete_bad_word_api(chat_id: str = Form(""), word: str = Form("")):
    cid = chat_id.strip()
    w = word.strip().lower()
    if not cid or not w:
        return JSONResponse({"ok": False, "error": "chat_id and word are required"}, status_code=400)
    group = await run_blocking(db.get_group, cid)
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    bad_words = group.get("bad_words", [])
    if w in bad_words:
        bad_words.remove(w)
        await run_blocking(db.update_group_setting, cid, "bad_words", bad_words)
        await run_blocking(db.log_event, f"🤬 Removed bad word '{w}' from group {cid} via dashboard")
    return JSONResponse({"ok": True, "bad_words": bad_words})


@app.post("/api/add_filter")
async def add_filter_api(chat_id: str = Form(""), trigger: str = Form(""), text: str = Form("")):
    cid = chat_id.strip()
    trig = trigger.strip().lower()
    txt = text.strip()
    if not cid or not trig or not txt:
        return JSONResponse({"ok": False, "error": "chat_id, trigger and text are required"}, status_code=400)
    group = await run_blocking(db.get_group, cid)
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    filters = group.get("filters", {})
    filters[trig] = {"type": "text", "text": txt}
    await run_blocking(db.update_group_setting, cid, "filters", filters)
    await run_blocking(db.log_event, f"🔍 Added auto-reply filter '{trig}' to group {cid} via dashboard")
    return JSONResponse({"ok": True, "filters": filters})


@app.post("/api/delete_filter")
async def delete_filter_api(chat_id: str = Form(""), trigger: str = Form("")):
    cid = chat_id.strip()
    trig = trigger.strip().lower()
    if not cid or not trig:
        return JSONResponse({"ok": False, "error": "chat_id and trigger are required"}, status_code=400)
    group = await run_blocking(db.get_group, cid)
    if not group:
        return JSONResponse({"ok": False, "error": "Group not found"}, status_code=404)
    filters = group.get("filters", {})
    if trig in filters:
        del filters[trig]
        await run_blocking(db.update_group_setting, cid, "filters", filters)
        await run_blocking(db.log_event, f"🔍 Removed auto-reply filter '{trig}' from group {cid} via dashboard")
    return JSONResponse({"ok": True, "filters": filters})


# ─────────────────────────────────────────────────────────────
# API — GROUP LOCK / UNLOCK
# ─────────────────────────────────────────────────────────────

@app.post("/api/group_lock")
async def group_lock(
    chat_id: str = Form(""),
    action:  str = Form("lock"),
):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        cid = int(chat_id.strip())
        if action == "lock":
            await run_blocking(bot_manager.bot.set_chat_permissions, cid, tg_types.ChatPermissions(can_send_messages=False))
            await run_blocking(db.log_event, f"🔒 Remote lock: group {cid}")
            return JSONResponse({"ok": True, "action": "locked"})
        elif action == "unlock":
            await run_blocking(bot_manager.bot.set_chat_permissions, cid, tg_types.ChatPermissions(
                can_send_messages=True, can_send_media_messages=True,
                can_send_other_messages=True, can_add_web_page_previews=True
            ))
            await run_blocking(db.log_event, f"🔓 Remote unlock: group {cid}")
            return JSONResponse({"ok": True, "action": "unlocked"})
        else:
            return JSONResponse({"ok": False, "error": "Use lock or unlock"}, status_code=400)
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


# ─────────────────────────────────────────────────────────────
# API — ADVANCED GROUP MANAGEMENT (Title, Description, Links)
# ─────────────────────────────────────────────────────────────

@app.post("/api/edit_group_title")
async def edit_group_title(chat_id: str = Form(""), title: str = Form("")):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        await run_blocking(bot_manager.bot.set_chat_title, int(chat_id.strip()), title.strip())
        await run_blocking(db.log_event, f"📝 Group title updated for {chat_id}: {title}")
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)

@app.post("/api/edit_group_description")
async def edit_group_description(chat_id: str = Form(""), description: str = Form("")):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        await run_blocking(bot_manager.bot.set_chat_description, int(chat_id.strip()), description.strip())
        await run_blocking(db.log_event, f"📝 Group description updated for {chat_id}")
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)

@app.get("/api/get_group_link")
async def get_group_link(chat_id: str):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        chat = await run_blocking(bot_manager.bot.get_chat, int(chat_id.strip()))
        link = chat.invite_link or "No public link"
        return JSONResponse({"ok": True, "link": link})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)

@app.post("/api/create_group_link")
async def create_group_link(chat_id: str = Form("")):
    if not bot_manager.bot:
        return JSONResponse({"ok": False, "error": "Bot not running"}, status_code=400)
    try:
        link = await run_blocking(bot_manager.bot.export_chat_invite_link, int(chat_id.strip()))
        await run_blocking(db.log_event, f"🔗 New invite link created for {chat_id}")
        return JSONResponse({"ok": True, "link": link})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


# ─────────────────────────────────────────────────────────────
# API — DATABASE DOWNLOAD (removed — PostgreSQL-only)
# ─────────────────────────────────────────────────────────────

@app.get("/api/download_database")
async def download_database():
    """SQLite is no longer supported — the database is PostgreSQL-only.

    Use a pg_dump/psql backup instead (see DEPLOY_GUIDE.md). This endpoint
    exists only to give a clear, honest response instead of a 404.
    """
    return JSONResponse(
        {"ok": False, "error": "SQLite is no longer supported. Use pg_dump/psql for backups (see DEPLOY_GUIDE.md)."},
        status_code=410
    )


# ─────────────────────────────────────────────────────────────
# API — MESSAGES (user DMs + group messages, with replies & export)
# ─────────────────────────────────────────────────────────────

@app.get("/api/messages/chats")
async def api_message_chats():
    from message_log import format_sent_at, iso_utc
    rows = await run_blocking(db.list_message_conversations, limit=5000)
    chats = {}
    for r in rows:
        chats[str(r["chat_id"])] = {
            "chat_id": r["chat_id"],
            "chat_type": r["chat_type"],
            "title": r["chat_title"] or r["chat_id"],
            "message_count": r["msg_count"],
            "last_user": r["last_user"],
            "last_text": r["last_text"],
            "last_type": r["last_type"],
            "last_at": iso_utc(r["last_at"]),
            "last_at_local": format_sent_at(r["last_at"]),
        }

    # Every group and user the bot knows about in the database, even when no
    # message has been captured for them yet (shown with an empty chat).
    try:
        for gid, g in (await run_blocking(db.get_all_groups) or {}).items():
            key = str(gid)
            if key in chats:
                continue
            chats[key] = {
                "chat_id": key, "chat_type": "supergroup",
                "title": g.get("name") or key, "message_count": 0,
                "last_user": None, "last_text": "", "last_type": None,
                "last_at": "", "last_at_local": "",
            }
        for uid, u in (await run_blocking(db.get_all_users) or {}).items():
            key = str(uid)
            if key in chats:
                continue
            title = u.get("name") or (("@" + u["username"]) if u.get("username") else key)
            chats[key] = {
                "chat_id": key, "chat_type": "private",
                "title": title, "message_count": 0,
                "last_user": None, "last_text": "", "last_type": None,
                "last_at": "", "last_at_local": "",
            }
    except Exception as e:
        logger.warning(f"messages: could not list groups/users: {e}")

    # Chats with real messages first (newest activity), then empty ones by name.
    active = sorted([c for c in chats.values() if c["message_count"]], key=lambda c: c["last_at"], reverse=True)
    empty = sorted([c for c in chats.values() if not c["message_count"]], key=lambda c: (c["title"] or "").lower())
    return {"ok": True, "chats": active + empty}


@app.get("/api/messages")
async def api_messages(chat_id: str, before: Optional[int] = None, limit: int = 200, q: Optional[str] = None):
    from message_log import serialize_message
    limit = max(1, min(int(limit or 200), 500))
    rows, has_more = await run_blocking(db.get_chat_messages, chat_id, before_id=before, limit=limit, search=(q or "").strip() or None)
    return {
        "ok": True,
        "messages": [serialize_message(r) for r in rows],
        "has_more": has_more,
    }


@app.get("/api/messages/export")
async def api_messages_export(chat_id: str, format: str = "txt"):
    from message_log import iter_export, safe_filename
    from fastapi.responses import StreamingResponse
    fmt = (format or "txt").lower()
    if fmt not in ("txt", "json", "csv"):
        return JSONResponse({"ok": False, "error": "format must be txt, json or csv"}, status_code=400)
    # Streamed in 1000-row batches: peak memory is one batch + one formatted
    # row (previously the whole chat up to 200k rows sat in RAM, twice).
    title = await run_blocking(db.get_chat_title, chat_id) or ""
    total = await run_blocking(db.count_chat_messages, chat_id)
    media_type = {"txt": "text/plain", "json": "application/json", "csv": "text/csv"}[fmt]
    filename = f"{safe_filename(title, chat_id)}_messages.{fmt}"

    def _stream():
        # Sync generator: Starlette iterates it in a threadpool, so the DB
        # batches never touch the event loop (and the DB lock is released
        # between batches rather than held for the whole download).
        for chunk in iter_export(db.iter_chat_messages_for_export(chat_id), fmt,
                                 chat_title=title, chat_id=str(chat_id), total=total):
            yield chunk.encode("utf-8")

    return StreamingResponse(
        _stream(),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ─────────────────────────────────────────────────────────────
# API — GROUP SYNCHRONIZATION
# ─────────────────────────────────────────────────────────────

@app.get("/api/sync_status")
async def api_sync_status():
    """JSON payload for the Group Synchronization dashboard section.

    Counts are based on what the bot actually registered — never a fabricated
    number. `members_total` (from the Bot API) is null unless Telegram
    actually provided it (supergroup count).
    """
    return await run_blocking(group_sync.get_sync_dashboard_data)


@app.get("/api/sync_jobs")
async def api_sync_jobs(chat_id: Optional[str] = None, limit: int = 50):
    from database import db
    return {"jobs": await run_blocking(db.get_sync_jobs, limit=limit, chat_id=chat_id)}


@app.post("/api/sync_group")
async def api_sync_group(chat_id: str = Form("")):
    """Manually trigger a sync job for a specific group (background)."""
    chat_id = chat_id.strip()
    # Supergroup IDs are negative (-100…): validate by parsing int, not
    # `isdigit()` — `"‑100123".isdigit()` is False, which rejected every
    # real supergroup submitted from the dashboard dropdown.
    try:
        int(chat_id)
    except ValueError:
        return RedirectResponse(url="/?error=SyncFailed:InvalidGroupID", status_code=303)
    job_id, msg = await run_blocking(group_sync.start_sync_job, chat_id, reason="manual", bot=bot_manager.bot)
    if job_id is None:
        return RedirectResponse(url=f"/?error=SyncFailed:{msg.replace(' ','_').replace(':','_')}", status_code=303)
    if "already exists" in msg:
        return RedirectResponse(url="/?success=SyncAlreadyRunning", status_code=303)
    return RedirectResponse(url="/?success=SyncStarted", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — TRACKING SYSTEM
# ─────────────────────────────────────────────────────────────

@app.get("/api/tracking/status")
async def tracking_status():
    return _json_response(await run_blocking(db.get_tracking_config))

@app.post("/api/tracking/destination")
async def set_tracking_destination(dest_id: str = Form("")):
    await run_blocking(db.set_tracking_destination, dest_id.strip())
    await run_blocking(db.log_event, f"👁️ Tracking destination set to {dest_id}")
    return RedirectResponse(url="/?success=TrackingDestinationUpdated", status_code=303)

@app.post("/api/tracking/add_user")
async def add_tracked_user(user_id: str = Form("")):
    uid = user_id.strip()
    if uid:
        await run_blocking(db.add_tracked_user, uid)
        await run_blocking(db.log_event, f"👁️ Started tracking user: {uid}")
    return RedirectResponse(url="/?success=UserTracked", status_code=303)

@app.post("/api/tracking/remove_user")
async def remove_tracked_user(user_id: str = Form("")):
    uid = user_id.strip()
    if uid:
        await run_blocking(db.remove_tracked_user, uid)
        await run_blocking(db.log_event, f"👁️ Stopped tracking user: {uid}")
    return RedirectResponse(url="/?success=UserTrackingStopped", status_code=303)

@app.post("/api/tracking/add_group")
async def add_tracked_group(group_id: str = Form("")):
    gid = group_id.strip()
    if gid:
        await run_blocking(db.add_tracked_group, gid)
        await run_blocking(db.log_event, f"👁️ Started tracking group: {gid}")
    return RedirectResponse(url="/?success=GroupTracked", status_code=303)

@app.post("/api/tracking/remove_group")
async def remove_tracked_group(group_id: str = Form("")):
    gid = group_id.strip()
    if gid:
        await run_blocking(db.remove_tracked_group, gid)
        await run_blocking(db.log_event, f"👁️ Stopped tracking group: {gid}")
    return RedirectResponse(url="/?success=GroupTrackingStopped", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — RANKING ANTI-SPAM CONTROL (dashboard)
# ─────────────────────────────────────────────────────────────

@app.get("/api/rank_spam/status")
async def rank_spam_status():
    try:
        from chat_activity import get_rank_spam_config
        return _json_response(await run_blocking(get_rank_spam_config))
    except Exception as e:
        return JSONResponse({"error": friendly_error(e)}, status_code=500)


@app.post("/api/rank_spam/update")
async def update_rank_spam(
    rank_spam_max: str = Form(""),
    rank_spam_window: str = Form(""),
    rank_spam_cooldown: str = Form(""),
):
    try:
        # Validate and clamp
        try:
            max_v = int(rank_spam_max.strip())
        except Exception:
            max_v = 4
        try:
            win_v = float(rank_spam_window.strip())
        except Exception:
            win_v = 4.0
        try:
            cd_v = int(rank_spam_cooldown.strip())
        except Exception:
            cd_v = 600
        max_v = max(2, min(20, max_v))
        win_v = max(1.0, min(60.0, win_v))
        cd_v = max(30, min(3600, cd_v))

        await run_blocking(db.update_config, "rank_spam_max", max_v)
        await run_blocking(db.update_config, "rank_spam_window", win_v)
        await run_blocking(db.update_config, "rank_spam_cooldown", cd_v)
        await run_blocking(db.log_event, f"🛡️ Ranking anti-spam updated: {max_v} msgs / {win_v:g}s -> {cd_v//60}min cooldown via dashboard")
        return RedirectResponse(url="/?success=RankSpamUpdated", status_code=303)
    except Exception as e:
        friendly_error(e)  # Log details without exposing them in the redirect.
        return RedirectResponse(url="/?error=RankSpamUpdateFailed", status_code=303)


# ─────────────────────────────────────────────────────────────
# API — LIVE LEADERBOARD FOR DASHBOARD
# ─────────────────────────────────────────────────────────────

@app.get("/api/rankings")
async def api_rankings(chat_id: str, mode: str = "overall", limit: int = 10, offset: int = 0):
    """Fetch live rankings for a group (for dashboard). mode: overall/today/week"""
    try:
        mode = mode.strip().lower()
        if mode not in ("overall", "today", "week"):
            mode = "overall"
        limit = max(1, min(50, limit))
        offset = max(0, offset)
        # Resolve ref_key for today/week
        ref_key = None
        if mode != "overall":
            try:
                from chat_activity import get_today, get_week_start
                ref_key = get_today() if mode == "today" else get_week_start()
            except Exception:
                ref_key = None
        entries = await run_blocking(db.get_chat_rankings, chat_id, mode=mode, ref_key=ref_key, limit=limit, offset=offset)
        total = await run_blocking(db.get_chat_total_messages, chat_id, mode=mode, ref_key=ref_key)
        total_users = await run_blocking(db.count_chat_rankings, chat_id, mode=mode, ref_key=ref_key)
        return _json_response({"ok": True, "entries": entries, "total": total, "total_users": total_users, "mode": mode})
    except Exception as e:
        return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)


@app.get("/api/rankings/image")
async def api_rankings_image(chat_id: str, mode: str = "overall"):
    """Return leaderboard PNG image for a group (dashboard preview + public page).

    Public by design (it is embedded in the no-auth leaderboard), which made it
    a CPU-exhaustion vector: every request re-ran ranking queries AND rendered
    a fresh Pillow image. Results are now cached briefly and the render runs on
    the threadpool (never on the event loop); clients may cache for 60s.
    """
    mode = (mode or "overall").strip().lower()
    if mode not in ("overall", "today", "week"):
        mode = "overall"
    cache_key = (str(chat_id), mode)
    now = _time.time()
    cached = _IMAGE_CACHE.get(cache_key)
    if cached and cached[0] > now:
        return Response(
            content=cached[1], media_type="image/png",
            headers={
                "Cache-Control": "public, max-age=60",
                "X-Cache": "HIT",
                "Content-Disposition": f'inline; filename="leaderboard_{chat_id}_{mode}.png"',
            },
        )

    async with _image_render_semaphore:
        try:
            ref_key = None
            if mode != "overall":
                try:
                    from chat_activity import get_today, get_week_start
                    ref_key = get_today() if mode == "today" else get_week_start()
                except Exception:
                    ref_key = None
            entries = await run_blocking(db.get_chat_rankings, chat_id, mode=mode, ref_key=ref_key, limit=10, offset=0)
            total = await run_blocking(db.get_chat_total_messages, chat_id, mode=mode, ref_key=ref_key)
            g = await run_blocking(db.get_group, chat_id)
            title = g.get("name", "") if g else ""

            def _render():
                from chat_activity import generate_leaderboard_image
                return generate_leaderboard_image(entries, mode.upper(), title, total_msgs=total)

            img_bytes = await run_blocking(_render)
            if img_bytes is None:
                return JSONResponse({"ok": False, "error": "No data to generate image"}, status_code=404)

            if len(_IMAGE_CACHE) > 200:      # bounded cache
                _IMAGE_CACHE.clear()
            _IMAGE_CACHE[cache_key] = (now + IMAGE_CACHE_TTL_SECONDS, img_bytes)
            return Response(
                content=img_bytes, media_type="image/png",
                headers={
                    "Cache-Control": "public, max-age=60",
                    "X-Cache": "MISS",
                    "Content-Disposition": f'inline; filename="leaderboard_{chat_id}_{mode}.png"',
                },
            )
        except Exception as e:
            return JSONResponse({"ok": False, "error": friendly_error(e)}, status_code=500)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
