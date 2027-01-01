"""Shared test doubles for Telegram handlers and the bot lifecycle.

FakeBot records handler registrations (so tests can invoke the *real*
handler functions from bot_handlers.register_handlers) and every API call.
FakeDB is a small stateful in-memory stand-in for database.Database covering
the moderation/warning surface the handlers use. No network, no Postgres.
"""
import threading
import time
from types import SimpleNamespace


def make_user(user_id, first_name="User", username=None, is_bot=False):
    return SimpleNamespace(id=user_id, first_name=first_name,
                           username=username, is_bot=is_bot)


def make_chat(chat_id, chat_type="supergroup", title="Room"):
    return SimpleNamespace(id=chat_id, type=chat_type, title=title,
                           first_name=None, username=None)


def make_message(text="", from_user=None, chat=None, reply_to=None, message_id=10):
    return SimpleNamespace(
        message_id=message_id, text=text, caption=None,
        chat=chat or make_chat(-1001),
        from_user=from_user or make_user(999, "Admin", "admin"),
        reply_to_message=reply_to,
        content_type="text",
    )


def reply_to(user):
    """A message that `user` sent (to be used as reply_to_message)."""
    return SimpleNamespace(from_user=user, message_id=99, text="hi",
                           chat=make_chat(-1001))


def make_callback(data, from_user=None, chat=None, message_text="orig", call_id="cb1"):
    message = SimpleNamespace(
        message_id=55, text=message_text,
        chat=chat or make_chat(-1001),
    )
    return SimpleNamespace(
        id=call_id, data=data,
        from_user=from_user or make_user(999, "Admin", "admin"),
        message=message,
    )


class FakeBot:
    """Records registrations and API calls; get_chat_member is configurable."""

    def __init__(self, admin_ids=(), member_status="member"):
        self.handlers = []       # {"kind", "filters", "func"}
        self.sent = []           # (method, chat_id, text, kwargs)
        self.api_calls = []      # (method, args, kwargs)
        self._admin_ids = set(admin_ids)
        self._member_status = member_status
        self.status_by_user = {}  # user_id -> status override
        self._seq = 1000

    # ── handler registration (decorator factories) ──────────────────
    def _register(self, kind, args, filters):
        def deco(fn):
            self.handlers.append({"kind": kind, "filters": filters, "func": fn})
            return fn
        return deco

    def message_handler(self, *a, **kw):
        return self._register("message", a, kw)

    def callback_query_handler(self, *a, **kw):
        return self._register("callback", a, kw)

    def chat_member_handler(self, *a, **kw):
        return self._register("chat_member", a, kw)

    def my_chat_member_handler(self, *a, **kw):
        return self._register("my_chat_member", a, kw)

    def middleware_handler(self, *a, **kw):
        return self._register("middleware", a, kw)

    def find_command_handler(self, command):
        for h in self.handlers:
            if h["kind"] == "message" and command in (h["filters"].get("commands") or []):
                return h["func"]
        raise AssertionError(f"no message handler registered for /{command}")

    def find_callback_handler(self, data):
        probe = SimpleNamespace(data=data)
        for h in self.handlers:
            if h["kind"] != "callback":
                continue
            fn = h["filters"].get("func")
            if fn is None:
                return h["func"]
            try:
                if fn(probe):
                    return h["func"]
            except Exception:
                continue
        raise AssertionError(f"no callback handler matched data={data!r}")

    def registered_commands(self):
        cmds = set()
        for h in self.handlers:
            if h["kind"] == "message":
                cmds.update(c.lower() for c in (h["filters"].get("commands") or []))
        return cmds

    # ── Telegram API surface used by handlers ───────────────────────
    def _rec(self, name, *a, **kw):
        self.api_calls.append((name, a, kw))

    def calls(self, name):
        return [c for c in self.api_calls if c[0] == name]

    def get_chat_member(self, chat_id, user_id):
        self._rec("get_chat_member", chat_id, user_id)
        if user_id in self.status_by_user:
            status = self.status_by_user[user_id]
        elif user_id in self._admin_ids:
            status = "administrator"
        else:
            status = self._member_status
        return SimpleNamespace(status=status, user=make_user(user_id))

    def get_chat_administrators(self, chat_id):
        self._rec("get_chat_administrators", chat_id)
        return [SimpleNamespace(user=make_user(a), status="administrator")
                for a in sorted(self._admin_ids)]

    def get_me(self):
        return make_user(424242, "GroupBot", "groupbot")

    def ban_chat_member(self, *a, **kw):
        self._rec("ban_chat_member", *a, **kw)

    def unban_chat_member(self, *a, **kw):
        self._rec("unban_chat_member", *a, **kw)

    def restrict_chat_member(self, *a, **kw):
        self._rec("restrict_chat_member", *a, **kw)

    def promote_chat_member(self, *a, **kw):
        self._rec("promote_chat_member", *a, **kw)

    def send_message(self, chat_id, text="", **kw):
        self._rec("send_message", chat_id, text, **kw)
        self.sent.append(("send_message", chat_id, text, kw))
        self._seq += 1
        return SimpleNamespace(message_id=self._seq)

    def reply_to(self, message, text="", **kw):
        chat_id = getattr(getattr(message, "chat", None), "id", None)
        self._rec("reply_to", message, text, **kw)
        self.sent.append(("reply_to", chat_id, text, kw))
        self._seq += 1
        return SimpleNamespace(message_id=self._seq)

    def delete_message(self, *a, **kw):
        self._rec("delete_message", *a, **kw)

    def answer_callback_query(self, *a, **kw):
        self._rec("answer_callback_query", *a, **kw)

    def edit_message_text(self, *a, **kw):
        self._rec("edit_message_text", *a, **kw)

    def edit_message_reply_markup(self, *a, **kw):
        self._rec("edit_message_reply_markup", *a, **kw)

    def pin_chat_message(self, *a, **kw):
        self._rec("pin_chat_member", *a, **kw)

    def unpin_chat_message(self, *a, **kw):
        self._rec("unpin_chat_message", *a, **kw)

    def __getattr__(self, name):
        # Any other Bot API method: record and return a harmless stub.
        if name.startswith("_"):
            raise AttributeError(name)

        def _recorder(*a, **kw):
            self.api_calls.append((name, a, kw))
            return None

        return _recorder


class FakeTeleBot(FakeBot):
    """FakeBot with the TeleBot constructor + blocking polling, for BotManager."""

    instances = []

    def __init__(self, token=None, parse_mode=None, **kw):
        super().__init__(admin_ids=set())
        self.token = token
        self._poll_stop = threading.Event()
        FakeTeleBot.instances.append(self)

    def infinity_polling(self, **kw):
        self._poll_stop.wait(timeout=30)

    def stop_polling(self):
        self._poll_stop.set()


class FakeDB:
    """Stateful in-memory moderation/warning DB with full call recording."""

    def __init__(self):
        self.config = {}
        self.group = {"max_warnings": 3, "warn_time": 0, "warn_mode": "ban"}
        self.bans = {}       # (chat_id, user_id) -> row dict
        self.mutes = {}
        self.warnings = {}   # (chat_id, user_id) -> count
        self.calls = []      # (method, args, kwargs)
        self.logs = []
        self.expired_mutes = []
        self.expired_bans = []
        self.pending_captchas = []
        self.lease_owner = None
        self.lease_heartbeat = 0.0
        self.users = {}      # user_id -> {"name":..., "first_name":...}

    def _rec(self, name, *a, **kw):
        self.calls.append((name, a, kw))

    def called(self, name):
        return [c for c in self.calls if c[0] == name]

    # config / directory -------------------------------------------------
    def get_config(self):
        return dict(self.config)

    def get_group(self, chat_id):
        return dict(self.group)

    def get_user(self, user_id):
        u = self.users.get(user_id) or self.users.get(str(user_id))
        return dict(u) if u else {}

    def log_event(self, event):
        self.logs.append(str(event))

    # polling lease (one getUpdates consumer per token) ----------------
    def acquire_bot_lease(self, stale_seconds=120, instance_id=None):
        instance_id = instance_id or "fake-instance"
        now = time.time()
        if (self.lease_owner is None or self.lease_owner == instance_id
                or now - self.lease_heartbeat >= stale_seconds):
            self.lease_owner = instance_id
            self.lease_heartbeat = now
            return True
        return False

    def refresh_bot_lease(self, instance_id=None):
        instance_id = instance_id or "fake-instance"
        if self.lease_owner == instance_id:
            self.lease_heartbeat = time.time()
            return True
        return False

    def bot_lease_owner(self):
        if self.lease_owner is None:
            return None
        return {"instance_id": self.lease_owner,
                "heartbeat_at": self.lease_heartbeat}

    def ensure_user(self, *a, **kw):
        self._rec("ensure_user", *a, **kw)

    def ensure_group(self, *a, **kw):
        self._rec("ensure_group", *a, **kw)

    # bans / mutes --------------------------------------------------------
    def ban_user(self, chat_id, user_id, duration_seconds=None, reason="Violation", banned_by=None):
        self._rec("ban_user", chat_id, user_id,
                  duration_seconds=duration_seconds, reason=reason, banned_by=banned_by)
        self.bans[(str(chat_id), str(user_id))] = {
            "chat_id": str(chat_id), "user_id": str(user_id),
            "reason": reason, "banned_by": banned_by,
            "unban_at": None if duration_seconds is None else f"+{duration_seconds}s",
        }

    def unban_user(self, chat_id, user_id):
        self._rec("unban_user", chat_id, user_id)
        self.bans.pop((str(chat_id), str(user_id)), None)

    def is_user_banned(self, chat_id, user_id):
        return (str(chat_id), str(user_id)) in self.bans

    def get_bans(self, chat_id):
        return [r for (c, _), r in self.bans.items() if c == str(chat_id)]

    def mute_user(self, chat_id, user_id, duration_seconds=None, reason="Spam", muted_by=None):
        self._rec("mute_user", chat_id, user_id,
                  duration_seconds=duration_seconds, reason=reason, muted_by=muted_by)
        self.mutes[(str(chat_id), str(user_id))] = {
            "chat_id": str(chat_id), "user_id": str(user_id),
            "reason": reason, "muted_by": muted_by,
            "unmute_at": None if duration_seconds is None else f"+{duration_seconds}s",
        }

    def unmute_user(self, chat_id, user_id):
        self._rec("unmute_user", chat_id, user_id)
        self.mutes.pop((str(chat_id), str(user_id)), None)

    def is_user_muted(self, chat_id, user_id):
        return (str(chat_id), str(user_id)) in self.mutes

    def get_mutes(self, chat_id):
        return [r for (c, _), r in self.mutes.items() if c == str(chat_id)]

    def get_expired_mutes(self):
        return list(self.expired_mutes)

    def get_expired_bans(self):
        return list(self.expired_bans)

    def get_all_pending_captchas(self):
        return list(self.pending_captchas)

    def remove_pending_captcha(self, chat_id, user_id):
        self._rec("remove_pending_captcha", chat_id, user_id)

    # warnings ------------------------------------------------------------
    def warn_add(self, chat_id, user_id, reason="", issued_by=None, warn_time=0, name="Unknown"):
        self._rec("warn_add", chat_id, user_id, reason, issued_by, warn_time, name)
        key = (str(chat_id), str(user_id))
        self.warnings[key] = self.warnings.get(key, 0) + 1
        return self.warnings[key]

    def warn_reset_chat(self, chat_id, user_id):
        self._rec("warn_reset_chat", chat_id, user_id)
        self.warnings[(str(chat_id), str(user_id))] = 0

    def warn_reset_user(self, user_id):
        self._rec("warn_reset_user", user_id)
        for key in list(self.warnings):
            if key[1] == str(user_id):
                self.warnings[key] = 0

    def warn_list(self, chat_id, user_id):
        n = self.warnings.get((str(chat_id), str(user_id)), 0)
        return [{"reason": "r"} for _ in range(n)]

    def warn_remove_one(self, chat_id, user_id):
        self._rec("warn_remove_one", chat_id, user_id)
        key = (str(chat_id), str(user_id))
        self.warnings[key] = max(0, self.warnings.get(key, 0) - 1)
        return self.warnings[key]

    def warn_expire(self, chat_id, user_id, warn_time=0):
        self._rec("warn_expire", chat_id, user_id, warn_time)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def _recorder(*a, **kw):
            self.calls.append((name, a, kw))
            return {}

        return _recorder
