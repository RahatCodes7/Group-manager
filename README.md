<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11"/>
  <img src="https://img.shields.io/badge/pyTelegramBotAPI-4.x-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white" alt="pyTelegramBotAPI"/>
  <img src="https://img.shields.io/badge/FastAPI-0.170.x-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI"/>
    <img src="https://img.shields.io/badge/PostgreSQL-31648C?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL"/>
  <img src="https://img.shields.io/badge/Pillow-13.x-3776AB?style=for-the-badge&logo=pillow&logoColor=white" alt="Pillow"/>
</p>

<h1 align="center">🛡️ Ultimate Group Manager</h1>

<p align="center">
  <b>Your all-in-one Telegram Group Management Bot</b><br/>
  Powerful moderation, anti-spam protection, smart welcomes, CAPTCHA verification,
  chat rankings &amp; activity statistics — plus a full web dashboard.
</p>

<p align="center">
  Keep your community <b>safe, clean and under control</b> — one bot to rule them all. ⚡
</p>

---

## ✨ Highlights

| 🛡️ Protection | ⚔️ Moderation | 🎉 Engagement | 📊 Intelligence |
|---|---|---|---|
| Anti-Spam flood control | Ban / Kick / Mute / Warn | Smart welcome (text/photo/GIF) | Live leaderboard **image** + **public website** |
| Anti-Link (invite blocking) | Time-based ban & mute | Goodbye messages | `/rankings` · `/top` · `/mystats` |
| Bad words auto-filter | Promote / Demote | Custom auto-reply filters | `/chatstats` + milestones |
| CAPTCHA join verification | Lock / Unlock group | Group rules | Activity system panel |
| Keyword Alert (@admin/help) | **Removewarn / Resetwarn** | **View on Website** (public) | Per-group daily/weekly stats |
| **Ranking Anti-Spam** (flood → cooldown) | Pin / Unpin / Delete | `/report` admin alerts | **Live Dashboard Leaderboard** |

---

## ✨ Interactive Dashboard (`/start`)

In private chat, `/start` opens a fully interactive dashboard — reachable from the
welcome message and every sub-page button:

- **⚙️ Commands** — directory of every command registered in the source, grouped by
  category, with descriptions, usage, examples and permissions (nothing invented).
- **❔ Help** — Help Center with real per-topic guides.
- **✨ About** — real project info: name, description, version (when configured),
  features, chat types, database, engine, developer and runtime status.
- **👨‍💻 Developer** — name, username, profile, support contact, support channel
  (`SUPPORT_CHANNEL`) and support group (via `/setgroup`) — hidden when unconfigured.
- **📢 Updates** — current version and *configured* release notes only; never fabricated.
- **➕ Add to Group** — deep link to add the bot to a group (`?startgroup=true`).

The dashboard is built from real config and live PostgreSQL data — no hardcoded
numbers, no simulated release notes, no fake features. Welcome media is optional
(`WELCOME_MEDIA`/`WELCOME_MEDIA_TYPE`) with automatic text fallback.

---

## 💬 Messages Viewer (Dashboard)

The web dashboard has a **💬 Messages** page with a Telegram-style dark layout:

- **Chats on the left** — every private chat with a user (DM with the bot) and every group,
  filterable by *Users* / *Groups* and searchable. Each shows the latest message and a count.
- **Conversation on the right** — messages as chat bubbles with sender names, dates and times
  (in `CHAT_ACTIVITY_TIMEZONE`). Replies show a quote of the message being answered; click the
  quote to jump to it.
- **Search** inside a chat, **Load older messages** for long histories, and live refresh every 15s.
- **Download** a chat as **TXT** (readable transcript), **JSON** (full data) or **CSV** (Excel-ready, UTF-8 BOM).

Messages are captured with a Telegram middleware, so existing commands and moderation behave exactly
as before. Only text and media captions/labels are stored (media files themselves are not).

**No environment setup is needed.** Capture is on and every message is kept by default. Optional overrides
(only if you want them):

| Variable | Default | Purpose |
|---|---|---|
| `MESSAGE_LOG_ENABLED` | `1` | `0` turns message capture off |
| `MESSAGE_LOG_RETENTION_DAYS` | `30` | Deletes messages older than this many days (hourly sweep). Set `0` to keep everything |

The chat list shows every group and user stored in the database, including ones with no captured
messages yet (marked "No messages captured yet").

---

### 📥 Importing old messages

Messages sent *before* the viewer was deployed are not in the database, and the Bot API cannot
fetch past chat history. To bring them in, export the chat from **Telegram Desktop**
(⋮ → *Export chat history* → Format **JSON**) and run:

```bash
python scripts/import_telegram_export.py result.json            # imports into DATABASE_URL
python scripts/import_telegram_export.py result.json --dry-run  # just count, write nothing
```

Re-running is safe: messages already present are skipped. Replies are linked when the replied-to
message is inside the same export. Media files are not imported, only their labels.

---

## 📖 Full Command List

### 🛡️ Anti-Spam & Protection
| Command | Description |
|---|---|
| `/antispam` | Toggle Anti-Spam (inline buttons) |
| `/antilink` | Toggle Anti-Link (inline buttons) |
| `/addbadword` | Add word to Auto-Mod filter |
| `/delbadword` | Remove word from filter |
| `/captcha` | CAPTCHA settings panel for new members |
| `/captchamutetime` | Auto-unmute time if CAPTCHA unsolved (e.g. `5m`) |
| `/captchakicktime` | Auto-kick time if CAPTCHA unsolved (e.g. `5m`) |
| `/setcaptchatext` / `/resetcaptchatext` | Custom / reset CAPTCHA button text |
| `/approve` | Toggle approve mode on/off |
| `/keywordalert` | Toggle Keyword Alert ON/OFF (admins) |
| `/setkeywords` | Set alert keywords (e.g. `@admin,help,support`) |

### ⚔️ Moderation
| Command | Description |
|---|---|
| `/ban` / `/unban` | Permanently ban / revoke ban |
| `/tban` / `/tmute` | Time-based ban / mute (e.g. `1d`, `2h`) |
| `/kick` | Remove user from group |
| `/mute` / `/unmute` | Restrict / restore talking |
| `/warn` | Issue a formal warning (includes reason, e.g. `/warn @user reason` or `/warn reason` as a reply) |
| `/dwarn` | Warn + delete the offender's message |
| `/swarn` | Silent warning (no chat reply; deletes the command + user's message) |
| `/rmwarn` / `/removewarn` / `/unwarn` / `/delwarn` | Remove the most recent warning |
| `/resetwarn` / `/clearwarn` | Clear warnings **in this group** (use the dashboard to clear a user across all groups) |
| `/warns` | View a user's warnings with reasons |
| `/warnings` | View warning config (limit, mode, expiry) |
| `/setwarnlimit` `<n>` | Set warn limit (1-20, default 3) |
| `/setwarnmode` `<action> [time]` | Set warn mode: `kick`, `ban`, `tban <TIME>`, `mute`, `tmute <TIME>` |
| `/setwarntime` `<time|off>` (alias `/warntime`) | Enable warning expiry (e.g. `/setwarntime 12w`) or `/setwarntime off` |
| `/mutelist` / `/banlist` | Show active mutes / bans (permanent `/ban`s are now recorded and listed) |
| `/promote` / `/demote` | Grant / remove Administrator rights |
| `/lock` / `/unlock` | Lock / unlock the group |
| `/pin` / `/unpin` | Pin / unpin messages |
| `/del` | Delete a replied message |
| `/purge [N]` / `/spurge [N]` | Delete messages from a replied message onward (reply to the starting message; `N` = max messages to delete; reply with `/spurge` for a quiet purge with no confirmation) |
| `/purgefrom` + `/purgeto` | Ranged purge: reply to the oldest message with `/purgefrom`, then reply to the newest with `/purgeto` (must be used within 3 minutes) |
| `/report` | Alert all admins (reply to an offending message; `@admin` as a reply works too) |
| `/reports on\|off` | Enable or disable user reports (admins; default on) |

### 🎉 Welcome & Engagement
| Command | Description |
|---|---|
| `/setwelcome` | Set welcome (reply to text/photo/GIF) |
| `/setleave` | Set goodbye (reply to text/photo/GIF) |
| `/addfilter` | Add auto-reply filter |
| `/removefilter` | Remove auto-reply filter |
| `/filters` | List active filters |
| `/rules` | Show group rules |
| `/send` | Bot sends a custom message |

### 📊 Chat Activity & Rankings
| Command | Description |
|---|---|
| `/rankings` | Show the chat activity leaderboard (with View on Website) |
| `/top` | Alias for `/rankings` |
| `/mystats` | Your personal chat statistics |
| `/chatstats` | This group's chat statistics |
| `/activity` | Chat activity system settings (admins) |
| `/resetactivity` | Reset chat activity stats (admins) |

### ⚙️ Utility
| Command | Description |
|---|---|
| `/start` | Interactive dashboard (welcome, commands, help, about, developer, updates) |
| `/help` | Full command list |
| `/info` | User profile & stats |
| `/id` | Get User/Chat IDs (for Dashboard) |
| `/settitle` / `/setdesc` | Change group title / description |
| `/link` | Fetch group invite link |
| `/admins` | List all group admins |
| `/locks` | Interactive per-type lock panel (sticker/media/url/forward/poll/…) |
| `/purge` / `/spurge` / `/purgefrom` + `/purgeto` | Bulk message deletion (ranged purge expires after 3 min) |
| `/ttt` / `/tttset` | Start a Tic-Tac-Toe game / toggle TTT in this group |
| `/setkeyword` / `/set_keyword` (alias `/setkeywords`) | Set keyword-alert words |
| `/keyword_alert` | Alias for `/keywordalert` |
| `/resetwarnings` | Alias of `/clearwarn` (clears warnings in **this group** only) |
| `/s_ban` / `/s_kick` / `/s_mute` | Developer-only shadow moderation (requires `shadow_admins` config) |
| `/setgroup` | Owner-only: set the main-group link, then **DMs an invite to every user in the database** |

---

## 📊 Chat Activity & Rankings System

A fully independent module that plugs into the bot without touching any existing feature.

- ✅ **Message tracking** — overall / daily / weekly, persisted in PostgreSQL, isolated per group
- 🏆 **Leaderboard image** — a dynamic dark/red PNG that auto-fits its height to the number of members
- 🌍 **Unicode font fallback** — renders Latin, Bangla, Devanagari, Arabic, Hebrew, Cyrillic, Hangul, CJK, emoji & flags correctly — **never blank** (fallback: display_name → username → ID → Unknown)
- 🎯 **Proportional bars** — top chatter is 100%, everyone else scaled relative to them
- 🔄 **Modes** — Overall / Today / Week + complete leaderboard with pagination buttons
- 🌐 **Public Website** — `GET /leaderboard?chat_id=-100xxx&mode=overall` — no login, non-admins can view; Telegram `🌐 View on Website` button (requires `PUBLIC_URL`)
- 📊 **Live Dashboard** — Data → **🏆 Leaderboard** with group selector, mode tabs, Top 10 table, pagination & image preview via `GET /api/rankings` & `GET /api/rankings/image`
- 🛡️ **Ranking Anti-Spam** — if a user sends > `RANK_SPAM_MAX` msgs within `RANK_SPAM_WINDOW` seconds, their msgs don't count for `RANK_SPAM_COOLDOWN` seconds (applies to everyone, even owner/admin) + group notification + **live dashboard control** (Settings → Ranking Anti-Spam)
- 👤 **`/mystats`** — your message totals + live group rank (ties share a rank; untracked users are *Unranked*)
- 👥 **`/chatstats`** — group totals, active members today, top chatter of the week
- 🎉 **Milestones** — user milestones (100 / 500 / 1K / 1.5K / 2K / 2.5K / 3K) and daily group milestones announced once
- 🎛️ **Admin panel** — `/activity` toggles tracking, milestones & the leaderboard globally or per group
- ⚙️ **Env-configurable** — `CHAT_ACTIVITY_ENABLED`, `CHAT_ACTIVITY_TIMEZONE` (default `Asia/Dhaka`), `RANK_SPAM_MAX` / `RANK_SPAM_WINDOW` / `RANK_SPAM_COOLDOWN` (default `4 / 4.0s → 10min`, dashboard overrides)

> 💡 Bot messages are never counted, group stats are fully isolated, and everything survives restarts. Runs entirely on PostgreSQL (e.g. Neon).

---

## 🔄 Group Synchronization (PostgreSQL)

The bot registers groups automatically and keeps that registry + the member
links table (`group_members`) in sync — **no fabricated counts, ever**:

- 🤖 **Auto-registration** — when the bot is added to a new group/supergroup, the group is registered in PostgreSQL (title, username, type, `bot_is_admin`).
- 👑 **Admin tracking** — when the bot gains/loses admin privileges in an existing group, the group record is updated (`bot_is_admin`).
- 👥 **Member registration** — joining members are upserted into the global `users` table and `group_members` (joined_at / membership_status = member / administrator / creator / restricted / left / kicked).
- 🚀 **High-speed sync engine** — background job per group: one bulk upsert for members, no per-member queries, duplicate jobs for the same group prevented atomically, progress persisted (`sync_jobs` table) so jobs resume safely after restarts.
- 📊 **Dashboard** — new **Data → Group Sync** section: total registered users / groups / memberships, currently syncing, successfully synced, failed/interrupted, last sync timestamp, progress, and a "Sync This Group" manual trigger.
- ⚠️ **Telegram limitation** — the Bot API cannot enumerate full group membership; only members revealed by join/leave events are tracked. Nothing is ever presented as a full-group import.

---

## 🚨 Keyword Alert System

- 🔑 **Trigger words** — per-group, default `@admin,admin,help,support` — fully customizable via `/setkeywords` or dashboard
- 👮 **Admin notify** — when a non-admin mentions a keyword, the bot tags all admins in the group **+ DMs each admin**
- ⏱️ **60s cooldown** per user per keyword per group — no spam
- 🎛️ **Toggle** — `/keywordalert` inline ON/OFF buttons + dashboard **Groups → Keyword** toggle + **Automod → 🚨 Keyword Alert** card
- 📊 **Dashboard** — `POST /api/keyword_alert/toggle` & `POST /api/keyword_alert/words`

---

## 🗂️ Project Structure

```
├── app.py                 # FastAPI dashboard + unified ASGI entry point
├── bot_manager.py         # Bot lifecycle: polling, 409-conflict handling, scheduler
├── bot_handlers.py        # All Telegram commands & handlers
├── chat_activity.py       # Rankings / activity system + leaderboard image generator
├── database.py            # DB layer (PostgreSQL via DATABASE_URL, auto-migration)
├── message_log/           # Messages viewer package
│   ├── capture.py         # Stores incoming user DMs + group messages (middleware)
│   ├── exporter.py        # TXT / JSON / CSV export
│   └── importer.py        # Imports a Telegram Desktop JSON export
├── scripts/
│   └── import_telegram_export.py  # CLI for the importer
├── templates/
│   ├── dashboard.html     # Main dashboard (Overview, Messages, Leaderboard, etc.)
│   └── leaderboard.html  # Public leaderboard (no auth)
├── .env.example           # Environment template
├── requirements.txt       # Python dependencies
├── render.yaml            # Render cloud deployment config
├── DEPLOY_GUIDE.md        # VPS / Render deployment guide
├── group_sync.py          # Background sync engine (registration + jobs)
└── tictactoe.py         # Tic-Tac-Toe game state machine
```

New `.py` files and folders are picked up by the Docker build automatically (the Dockerfile copies the whole project, minus what `.dockerignore` excludes).

---

## 🧰 Tech Stack

- **Language:** Python 3.11
- **Bot framework:** pyTelegramBotAPI 4.x
- **Backend:** FastAPI + Uvicorn (ASGI)
- **Database:** PostgreSQL via `DATABASE_URL` — thread-safe connection pool, auto-migration
- **Images:** Pillow (leaderboard rendering)
- **Security:** `captcha` package for join verification, `ADMIN_PASSWORD` for dashboard auth
- **Config:** `.env` + database-backed settings (`python-dotenv`)

---

## 📦 Dependency management

`requirements.txt` pins **major** versions (`fastapi>=0.115,<1.0`, …) so a
fresh install cannot silently cross a breaking release.

`requirements.lock` pins **exact** versions that this project was verified
against. Use it when you want byte-for-byte reproducible deploys:

```bash
pip install -r requirements.lock     # reproducible
pip install -r requirements.txt      # allowed-patch-range
```

Dev/CI-only tools live in `requirements-dev.txt` (pytest, pyflakes).

## 🚀 Quick Start

```bash
# 1. Clone & install
pip install -r requirements.txt

# 2. Configure your bot (token in env or database)
#    copy template and fill:
cp .env.example .env
#    edit .env: BOT_TOKEN, OWNER_USERNAME, optional PUBLIC_URL/ADMIN_PASSWORD

# 3. Run everything (dashboard + bot in one process)
python -m uvicorn app:app --host 0.0.0.0 --port 8000
# Dashboard: http://localhost:8000
# Public leaderboard: http://localhost:8000/leaderboard?chat_id=-100xxx&mode=overall
```

> The database (PostgreSQL via `DATABASE_URL`) and all tables are created and migrated automatically on first run.

---

## ☁️ Deployment

- **Render** — see `render.yaml` (set `BOT_TOKEN`, `DATABASE_URL`, `PUBLIC_URL`, `ADMIN_PASSWORD` in the dashboard).
- **Railway** — same env vars, `up.railway.app` domain becomes `PUBLIC_URL`.
- **Docker** — multi-stage, non-root, health-checked container (`docker build -t group-manager .` — see [`DEPLOY_GUIDE.md`](DEPLOY_GUIDE.md)).
- **VPS** — step-by-step guide in [`DEPLOY_GUIDE.md`](DEPLOY_GUIDE.md) (Docker + `uvicorn`; run it under `systemd`, `tmux` or `pm2` yourself — the guide does not script that).

### Optional Environment Variables

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | *(from DB)* | Your Telegram bot token |
| `DATABASE_URL` | *(none — required)* | PostgreSQL URL (e.g. Neon). No SQLite fallback exists — without it the bot cannot start |
| `PUBLIC_URL` | *(none)* | Public base URL for Telegram “View on Website” buttons (e.g. `https://your-app.onrender.com`) — also accepts `LEADERBOARD_URL`, `RENDER_EXTERNAL_URL` |
| `ADMIN_PASSWORD` | *(open)* | Dashboard password — if set, `/` requires login at `/login` (also `DASHBOARD_PASSWORD`) |
| `AUTH_REQUIRE_PASSWORD` | *(off)* | `1` = **fail closed**: the dashboard refuses to serve data when no `ADMIN_PASSWORD` is set (recommended — this bot stores every message) |
| `ADMIN_SESSION_HOURS` | `720` | Dashboard login lifetime. Sessions are HMAC-signed and expire server-side |
| `ADMIN_LEGACY_COOKIE_MIGRATION_UNTIL` | *(unset = rejected)* | Deadline (unix ts or ISO-8601 UTC) until which the legacy static `admin_auth` cookie is honored once and upgraded to a signed session; afterwards it is rejected and cleared |
| `ADMIN_COOKIE_SECURE` | *(auto)* | Force (`1`) or disable (`0`) the `Secure` flag on the session cookie; unset = Secure on HTTPS or `X-Forwarded-Proto: https` |
| `TRUSTED_PROXY_COUNT` | `0` | Trusted reverse-proxy hops in front of the app (use `1` on Render) so login throttling keys on the real client IP; `0` ignores `X-Forwarded-For` |
| `LOG_RETENTION_DAYS` | `30` | Dashboard event-log retention in days; older rows are pruned daily. `0` = keep everything |
| `OWNER_ID` | *(none)* | **Numeric** Telegram ID of the owner. Preferred over `OWNER_USERNAME`: usernames can be recycled, IDs cannot |
| `MESSAGE_LOG_RETENTION_DAYS` | `30` | Messages older than this are deleted hourly. Set `0` to keep everything forever |
| `FONT_DIR` | *(bundled)* | Extra font directory for the leaderboard image (bundled `fonts/` is searched automatically) |
| `LEADERBOARD_IMAGE_CACHE_SECONDS` | `60` | Cache TTL for the otherwise-public leaderboard PNG |
| `CHAT_ACTIVITY_ENABLED` | `1` | Master switch for the whole Chat Activity system |
| `CHAT_ACTIVITY_TIMEZONE` | `Asia/Dhaka` | IANA timezone for daily/weekly leaderboards |
| `RANK_SPAM_MAX` | `4` | Max msgs before ranking cooldown (2-20, dashboard overrides) |
| `RANK_SPAM_WINDOW` | `4.0` | Window seconds for ranking anti-spam (1-60s) |
| `RANK_SPAM_COOLDOWN` | `600` | Cooldown seconds after flood (30-3600s, e.g. 600 = 10min) |
| `OWNER_USERNAME` | *(from DB)* | Bot owner username (no @) |
| `SUPPORT_CHANNEL` | *(none)* | Support channel username (no @) |
| `BOT_NAME` | `MISS WAGURI` | Bot display name — welcome card, About page, join instructions |
| `BOT_VERSION` | *(hidden)* | Bot version — omit to hide the version line (never fabricated) |
| `BOT_USERNAME` | *(live)* | Bot @username for the Add-to-Group deep link (defaults to the live Telegram username) |
| `WELCOME_MEDIA` / `WELCOME_MEDIA_TYPE` | *(text)* | Welcome media (`photo`/`video`/`animation`) sent with the dashboard — auto download+upload retry when Telegram cannot fetch the URL, then text fallback |
| `DEVELOPER_NAME` / `DEVELOPER_USERNAME` / `DEVELOPER_URL` | *(hidden)* | Developer page — hidden when unconfigured |
| `SUPPORT_URL` | *(hidden)* | Support contact URL (developer page) — hidden when unconfigured |
| `UPDATE_CHANNEL_URL` | `SUPPORT_CHANNEL` | Updates-channel URL (username or full URL) on the Updates page |
| `GITHUB_URL` | *(hidden)* | GitHub repo link (developer page) |
| `OTHER_PROJECTS` | *(hidden)* | Free-text other projects (developer page) |
| `UPDATE_CHANGELOG` | *(hidden)* | Release notes shown on the Updates page — never fabricated, hidden when unconfigured |

---

## 🛠️ Development Notes

- Handlers are registered through `register_handlers(bot)` / `register_chat_handlers(bot)`.
- `bot_manager.py` detects Telegram `409 Conflict` errors (duplicate polling instance) and backs off with a clear diagnostic instead of crash-looping; a DB polling lease also makes any duplicate instance refuse to start polling at all.
- All dynamic user names in messages are HTML-escaped before rendering.
- The leaderboard image returns `None` when a group has no activity — the bot gracefully falls back to a text message.
- Ranking anti-spam is independent of moderation anti-spam — it only affects leaderboard counting, not message deletion.
- Public leaderboard (`/leaderboard`, `/lb`) is **no-auth** by design; admin dashboard (`/`) is protected by `ADMIN_PASSWORD` when set.

---

<p align="center">
  Made with ❤️ · <b>Ultimate Group Manager</b> — powerful tools, simple control, one bot.
</p>
