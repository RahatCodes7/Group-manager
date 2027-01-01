# Contributing

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env   # set BOT_TOKEN + DATABASE_URL (PostgreSQL; no SQLite fallback)
```

Most tests run without a database. For the PostgreSQL-backed tests, point
`DATABASE_URL` at a throwaway database (CI does this with a postgres:16
service):

```bash
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/groupbot_test pytest tests -q
```

## Before opening a PR

```bash
python -m pyflakes .          # must be clean (CI hard-fails)
python -m pytest tests -q     # must pass; coverage gate is 35% in CI
docker build -t groupbot:ci . # validates requirements.lock
```

## Conventions that the test suite enforces

- **Async endpoints never call blocking code directly.** `app.py` is
  `async def` throughout; DB/Telegram work goes through `run_blocking(...)`.
  `tests/test_event_loop_offload.py` fails CI otherwise.
- **JSON responses with DB rows use `_json_response(...)`** (or
  `jsonable_encoder`): psycopg2 returns `datetime` objects that plain
  `json.dumps` cannot serialize (this 500'd `/api/users` in production).
- **User-controlled text in the dashboard** must go through `esc()` (HTML),
  `escjs()` (inside inline JS handlers), or the `|jsattr` Jinja filter
  (server-rendered handler arguments) — never raw interpolation.
- **CSV exports** must pass cell values through `csv_safe()` (formula
  injection), and **LIKE searches** must escape `%`/`_`/`\` wildcards.
- **Env parsing**: use `env_parse.env_int/env_float` (invalid values fall
  back to defaults instead of crashing boot) and document new variables in
  both `.env.example` and the README table (docs tests enforce this).
- **No bare `except:`** and no swallowed commit failures: log with
  `logger.exception(...)` (see `database.py`).
- **New bot commands** must be registered in `bot_handlers.py` (or
  `chat_activity.py`) and pass `tests/test_docs_consistency.py` — the
  README/dashboard menu may only advertise commands that exist.
- **Tests should be behavioral**: invoke real handlers/managers using the
  fakes in `tests/fake_telegram.py` (`FakeBot`, `FakeDB`) rather than
  asserting on source-code substrings.

## Dependencies

`requirements.txt` declares bounded ranges; `requirements.lock` is the
full transitive pin set used by Docker. If you change dependencies,
regenerate the lock from a clean venv (`pip freeze` the runtime closure)
and keep every pin within the `requirements.txt` specifiers — CI checks.

## Commits

Imperative, scoped subjects (`fix(db): …`, `test: …`, `ci: …`), one logical
change per commit, with a body explaining the *why*.
