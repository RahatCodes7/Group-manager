# 🚀 Group Manager — VPS / Render Deployment Guide

PostgreSQL-only setup. No SQLite files are used anywhere — every feature
(users, groups, warnings, bans, chat activity, tictactoe, sync) runs on
PostgreSQL via `DATABASE_URL`.

## 🔑 What you need (credentials via env vars only)

| Variable | Required | Description |
|---|---|---|
| `BOT_TOKEN` | ✅ (or DB) | Your Telegram bot token (from @BotFather) |
| `DATABASE_URL` | ✅ | PostgreSQL URL, e.g. `postgresql://user:pass@host:5432/dbname` |
| `OWNER_USERNAME` | ✅ | Your Telegram username, without `@` (owner of the bot) |
| `ADMIN_PASSWORD` | optional | Dashboard password; without it the dashboard is open |
| `SUPPORT_CHANNEL` | optional | Support channel username, without `@` |
| `PUBLIC_URL` | optional | Public base URL of the app (e.g. `https://your-app.onrender.com`) |
| `CHAT_ACTIVITY_ENABLED` | optional | `1` (default) or `0` |
| `CHAT_ACTIVITY_TIMEZONE` | optional | IANA zone, default `Asia/Dhaka` |

> ⚠️ **Never hardcode credentials in source files.** `DATABASE_URL` and
> `BOT_TOKEN` are read exclusively from your environment (or a local `.env`
> file that is git-ignored). The bot will NOT work without a valid
> `DATABASE_URL`.

## 🌐 Step 1 — Install Dependencies

```bash
pip install -r requirements.txt
```

## 🚀 Step 2 — Start the Engine

Unified ASGI app (FastAPI dashboard + bot polling in the same process):

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

Dashboard: `http://localhost:8000`

### 🐳 Docker

The repo ships a production-ready multi-stage Dockerfile (build → slim
runtime), a non-root runtime user, a `/health` HEALTHCHECK and a
`$PORT`-aware CMD:

```bash
docker build -t group-manager .
docker run -d -p 8000:8000 \
  -e BOT_TOKEN=... \
  -e DATABASE_URL=postgresql://user:pass@host:5432/dbname \
  -e OWNER_USERNAME=your_username \
  group-manager
```

The container listens on `$PORT` (default `8000`) and exposes the public
`/health` endpoint. Set the same env vars as the Render/VPS path — all
credentials stay in env vars, never in the image.

## 🗄️ Step 3 — PostgreSQL Migration & Backups

The schema is created and migrated automatically on first run — just point
`DATABASE_URL` at an empty database.

For backups use the standard PostgreSQL tools (the app is PG-only and does
not create or export SQLite files):

```bash
# Backup
PGPASSWORD=... pg_dump -h host -p 5432 -U postgres -d dbname > backup.sql

# Restore
PGPASSWORD=... psql -h host -p 5432 -U postgres -d dbname < backup.sql
```

## 🔄 Step 4 — First Deploy

1. Set `BOT_TOKEN` + `DATABASE_URL` (+ optional vars) in Render/VPS env.
2. Start the app. The dashboard auto-starts the bot and all tables are created.
3. Add the bot to your group as an admin — it auto-registers the group and
   members from join/leave events.

## ⚠️ Known Telegram Limitations

The Telegram Bot API cannot enumerate the full membership of a group. The
bot registers exactly the members it sees via `chat_member` /
`new_chat_members` / `left_chat_member` events, and keeps that list in sync.
It never claims to have imported every member of a group.

## 🔒 Security checklist (do these on every public deployment)

This bot **stores every group message and private DM** it receives (see the
Messages viewer). Because of that, an unprotected dashboard is a data leak.

1. **Set `ADMIN_PASSWORD`** — without it the dashboard (including
   `/api/messages` and exports) is reachable by anyone who finds the URL.
2. **Set `AUTH_REQUIRE_PASSWORD=1`** — makes the dashboard *refuse* to serve
   data if no password is configured, instead of falling open.
3. **Set `OWNER_ID`** (numeric) instead of relying on `OWNER_USERNAME`.
   Telegram usernames can be released and re-registered by someone else; a
   recycled handle must not inherit owner rights.
4. **Decide on message retention.** `MESSAGE_LOG_RETENTION_DAYS` defaults to
   **30** days. Set `0` to keep everything (larger storage + privacy surface).
5. **Serve over HTTPS** (Render/Railway do). The session cookie is marked
   `Secure` automatically when the request arrives over HTTPS.
6. **Never share `BOT_TOKEN`.** One `getUpdates` consumer per token — a
   the bot enforces this with a DB polling lease — a second instance
   refuses to start polling instead of causing 409 conflicts.

Login is rate-limited (5 failures / 5 min / IP) and sessions are HMAC-signed
with a server-enforced expiry (`ADMIN_SESSION_HOURS`, default 720h). Changing
`ADMIN_PASSWORD` invalidates every existing session. Behind a reverse proxy
(Render etc.) set `TRUSTED_PROXY_COUNT=1` so the throttle keys on the real
client IP instead of the proxy's; the session cookie also picks up `Secure`
from `X-Forwarded-Proto: https` (override with `ADMIN_COOKIE_SECURE`).

## 🔤 Fonts (leaderboard image)

The leaderboard renders user names as a PNG. `python:3.11-slim` ships **no**
fonts, so Bangla/Devanagari/Arabic/CJK/emoji names rendered as empty boxes.

The Docker image now installs `fonts-noto-core` + `fonts-noto-color-emoji`.
On non-Docker hosts, either install those packages or drop the `.ttf` files
into the repo's `fonts/` directory (searched automatically), or point
`FONT_DIR` at an existing font directory.
