import threading
import telebot
from telebot import apihelper
from database import db, PROCESS_INSTANCE_ID
from duration import parse_duration_secs
import logging
import time
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class BotManager:
    def __init__(self):
        self.bot = None
        self.thread = None
        self._stop_event = threading.Event()
        self.scheduler_thread = None
        # Each scheduler run gets its OWN stop event. Previously one shared
        # event was cleared on every start, which resurrected scheduler threads
        # that were mid-sleep from a previous run — leaking a thread per restart
        # and firing duplicate "Auto-Unban/Unmute" messages forever.
        self._scheduler_stop = threading.Event()
        # Serialises start_bot/stop_bot so two concurrent dashboard requests
        # cannot spawn two pollers/schedulers for the same token.
        self._lifecycle_lock = threading.RLock()
        # Polling-lease identity: unique per manager object so two
        # BotManager instances in one process (tests, double wiring)
        # still exclude each other, while a same-manager restart
        # re-acquires instantly.
        self._instance_id = f"{PROCESS_INSTANCE_ID}:{id(self):x}"
        self._lease_unverified = False
        self._lease_lost_logged = False

    def _join_scheduler(self, timeout=10):
        """Stop and join the current scheduler thread (no-op when absent)."""
        self._scheduler_stop.set()
        t = self.scheduler_thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)
        self.scheduler_thread = None

    def start_bot(self):
        # Idempotent DDL for tic-tac-toe tables; owned here (and by the app
        # lifespan) instead of at import time in bot_handlers.
        try:
            from tictactoe import init_db as _ttt_init_db
            _ttt_init_db()
        except Exception:
            logger.exception("Tic-tac-toe DB init failed at bot start; "
                             "games unavailable until the database is reachable")
        config = db.get_config()
        # The database is the runtime source of truth (seeded from the env
        # on first boot), so a Save & Apply in the dashboard takes effect on
        # restart — the env var is only a fallback for a fresh install.
        token = config.get("bot_token", "").strip() or os.environ.get("BOT_TOKEN", "").strip()
        is_running = config.get("is_running", False)

        if not token:
            logger.warning("Bot token is not configured. Cannot start.")
            return False

        if not is_running:
            logger.info("Bot is set to stopped in config.")
            return False

        with self._lifecycle_lock:
            if self.thread and self.thread.is_alive():
                logger.info("Bot is already running.")
                return True
            return self._start_bot_locked(token)

    def _start_bot_locked(self, token):
        try:
            # Fresh events per run — old threads keep their own (set) events
            # and therefore always exit instead of being resurrected.
            self._stop_event = threading.Event()
            self._scheduler_stop = threading.Event()
            self._lease_lost_logged = False
            # Telegram allows exactly ONE getUpdates consumer per token;
            # a second poller (duplicate deploy, leftover process)
            # causes 409 conflicts and stolen updates. Claim the DB
            # polling lease first and refuse to start without it.
            try:
                leased = db.acquire_bot_lease(instance_id=self._instance_id)
            except Exception as e:
                logger.warning(f"Polling lease check unavailable ({e}); "
                               "starting without duplicate-instance protection")
                leased = True
                self._lease_unverified = True
            else:
                self._lease_unverified = False
            if not leased:
                owner = {}
                try:
                    owner = db.bot_lease_owner() or {}
                except Exception:
                    pass
                logger.error(
                    "❌ Another bot instance is already polling with this token "
                    f"(instance={owner.get('instance_id', '?')}, last heartbeat "
                    f"{owner.get('heartbeat_at', '?')}). Refusing to start a "
                    "second poller — Telegram allows only one getUpdates "
                    "consumer per token (409 Conflict otherwise). "
                    "Stop the other instance first.")
                try:
                    db.log_event("🚫 Bot start refused: another instance is already polling (duplicate-instance protection)")
                except Exception:
                    pass
                return False
            # Middleware lets the Message Log observe every incoming message
            # without consuming it (see message_log/capture.py). Must be set before TeleBot().
            apihelper.ENABLE_MIDDLEWARE = True
            self.bot = telebot.TeleBot(token, parse_mode=None)

            from bot_handlers import register_handlers
            register_handlers(self.bot)

            logger.info("Starting bot polling thread...")
            self.thread = threading.Thread(
                target=self._run_polling, args=(self._stop_event,),
                daemon=True, name="BotPollingThread",
            )
            self.thread.start()

            # Start auto-unmute/unban scheduler with its own stop event
            self.scheduler_thread = threading.Thread(
                target=self._run_scheduler, args=(self._scheduler_stop,),
                daemon=True, name="SchedulerThread",
            )
            self.scheduler_thread.start()

            db.log_event("🚀 Bot engine started")
            return True
        except Exception as e:
            logger.error(f"Failed to start bot: {e}")
            db.log_event(f"❌ Bot start error: {e}")
            self.bot = None
            return False

    def _run_polling(self, stop_event=None):
        stop_event = stop_event or self._stop_event
        consecutive_conflicts = 0
        while not stop_event.is_set():
            try:
                logger.info("Polling started.")
                # We MUST include 'chat_member' in allowed_updates to receive status changes for all members in supergroups
                self.bot.infinity_polling(
                    timeout=20,
                    long_polling_timeout=15,
                    allowed_updates=['message', 'callback_query', 'chat_member', 'my_chat_member', 'chat_join_request']
                )
            except Exception as e:
                msg = str(e)
                if "409" in msg or "Conflict" in msg or "other getUpdates" in msg:
                    # Telegram allows exactly ONE getUpdates consumer per token.
                    consecutive_conflicts += 1
                    logger.error(
                        "Telegram polling conflict (409): another bot instance is already "
                        "receiving updates for this token. Only one process may call "
                        "getUpdates per token, so stop the other instance before this one "
                        "can run (check other terminal windows, the dashboard start/stop "
                        "toggle, or another deployed copy sharing BOT_TOKEN). "
                        f"Retrying in 30s. ({consecutive_conflicts} consecutive conflicts)"
                    )
                    # Event-based wait so stop_bot() interrupts it immediately
                    stop_event.wait(30)
                    continue
                consecutive_conflicts = 0
                logger.error(f"Polling error: {e}")
                stop_event.wait(5)
        logger.info("Bot polling thread stopped.")

    def _refresh_polling_lease(self):
        """Keep the single-poller lease; stop polling if it was taken over.

        Returns True when this instance holds the lease (normal sweep),
        False when another instance owns it (caller skips the sweep).
        Database errors mid-run fail open (True) with a warning — only a
        definitive "owned by someone else" answer stops our polling,
        which is what prevents 409 update-stealing.
        """
        if getattr(self, "_lease_unverified", False):
            return True
        try:
            held = db.refresh_bot_lease(instance_id=self._instance_id)
        except Exception as e:
            logger.warning(f"Polling lease refresh failed ({e}); continuing")
            return True
        if held:
            self._lease_lost_logged = False
            return True
        if not self._lease_lost_logged:
            self._lease_lost_logged = True
            logger.error(
                "❌ Polling lease taken over by another instance — stopping "
                "polling to avoid 409 conflicts. Stop the duplicate instance, "
                "then restart the bot from the dashboard.")
            try:
                db.log_event("🚫 Polling lease lost to another instance; polling stopped (duplicate-instance protection)")
            except Exception:
                pass
        try:
            self._stop_event.set()
        except Exception:
            pass
        try:
            if self.bot is not None:
                self.bot.stop_polling()
        except Exception:
            pass
        return False

    def _run_scheduler(self, stop_event=None):
        """Background scheduler for auto-unmute and auto-unban.

        Receives its own `stop_event` (one per run) so a restart can never
        resurrect a thread from a previous generation.
        """
        stop_event = stop_event or self._scheduler_stop
        logger.info("Auto-unmute scheduler started.")
        while not stop_event.is_set():
            try:
                if not self._refresh_polling_lease():
                    # Lease held by another instance: skip this sweep so
                    # expiries are not processed by two instances (the
                    # owning instance handles them).
                    stop_event.wait(30)
                    continue
                # Check for expired mutes
                expired_mutes = db.get_expired_mutes()
                for mute in expired_mutes:
                    try:
                        chat_id = int(mute['chat_id'])
                        user_id = int(mute['user_id'])

                        # Unmute in Telegram
                        self.bot.restrict_chat_member(
                            chat_id, user_id,
                            permissions=telebot.types.ChatPermissions(
                                can_send_messages=True,
                                can_send_audios=True,
                                can_send_documents=True,
                                can_send_photos=True,
                                can_send_videos=True,
                                can_send_video_notes=True,
                                can_send_voice_notes=True,
                                can_send_polls=True,
                                can_send_other_messages=True,
                                can_add_web_page_previews=True,
                            )
                        )
                        # Remove from database
                        db.unmute_user(chat_id, user_id)
                        logger.info(f"Auto-unmuted user {user_id} in chat {chat_id}")
                        db.log_event(f"🔊 Auto-unmute: {user_id} in {chat_id}")
                        try:
                            self.bot.send_message(chat_id, f"🔊 <b>Auto-Unmute:</b>\nUser <code>{user_id}</code> is now unmuted as their restriction time has expired.", parse_mode="HTML")
                        except Exception as e:
                            logger.error(f"Failed to send auto-unmute alert: {e}")
                    except Exception as e:
                        logger.error(f"Error auto-unmuting user: {e}")

                # Check for expired bans
                expired_bans = db.get_expired_bans()
                for ban in expired_bans:
                    try:
                        chat_id = int(ban['chat_id'])
                        user_id = int(ban['user_id'])

                        # Unban in Telegram
                        self.bot.unban_chat_member(chat_id, user_id)
                        # Remove from database
                        db.unban_user(chat_id, user_id)
                        logger.info(f"Auto-unbanned user {user_id} in chat {chat_id}")
                        db.log_event(f"🕊️ Auto-unban: {user_id} in {chat_id}")
                        try:
                            self.bot.send_message(chat_id, f"🕊️ <b>Auto-Unban:</b>\nUser <code>{user_id}</code> is now unbanned as their restriction time has expired.", parse_mode="HTML")
                        except Exception as e:
                            logger.error(f"Failed to send auto-unban alert: {e}")
                    except Exception as e:
                        logger.error(f"Error auto-unbanning user: {e}")

                # ── CAPTCHA: check pending captchas for kick/mute timeouts ──
                try:
                    from datetime import datetime, timezone

                    def _parse_join_time(val):
                        """Parse join_time from the DB (SQLite or PostgreSQL) into an aware UTC datetime.

                        SQLite stores 'YYYY-MM-DD HH:MM:SS'; PostgreSQL stores timestamps
                        with fractional seconds and/or a timezone suffix, which strptime
                        cannot read. Be liberal in what we accept.
                        """
                        if not val:
                            return None
                        s = str(val).strip()
                        # join_time is stored as a UTC string (see
                        # db.add_pending_captcha) — always return aware UTC
                        # so elapsed math against datetime.now(timezone.utc)
                        # is consistent (previously naive-vs-utcnow()).
                        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
                            try:
                                return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
                            except ValueError:
                                pass
                        try:
                            dt = datetime.fromisoformat(s)
                        except Exception:
                            return None
                        if dt.tzinfo is None:
                            return dt.replace(tzinfo=timezone.utc)
                        return dt.astimezone(timezone.utc)

                    pending = db.get_all_pending_captchas()
                    now = datetime.now(timezone.utc)
                    _group_data_cache = {}   # get_group once per chat per sweep

                    for pc in pending:
                        try:
                            chat_id  = int(pc['chat_id'])
                            user_id  = int(pc['user_id'])
                            # Parse join_time stored as UTC string
                            join_time = _parse_join_time(pc.get('join_time', ''))
                            if join_time is None:
                                continue
                            elapsed = (now - join_time).total_seconds()

                            if chat_id not in _group_data_cache:
                                _group_data_cache[chat_id] = db.get_group(chat_id) or {}
                            group_data   = _group_data_cache[chat_id]
                            kick_enabled = group_data.get('captcha_kick', 0)
                            kick_time    = group_data.get('captcha_kick_time', '')
                            mute_time    = group_data.get('captcha_mute_time', '')

                            kick_secs = parse_duration_secs(kick_time)
                            mute_secs = parse_duration_secs(mute_time)

                            # Priority: kick > mute auto-unmute
                            if kick_enabled and kick_secs and elapsed >= kick_secs:
                                try:
                                    self.bot.ban_chat_member(chat_id, user_id)
                                    self.bot.unban_chat_member(chat_id, user_id)  # kick = ban then unban
                                    db.remove_pending_captcha(chat_id, user_id)
                                    db.log_event(f"👢 CAPTCHA kick: {user_id} from {chat_id} (didn't solve in time)")
                                    try:
                                        self.bot.send_message(
                                            chat_id,
                                            f"👢 <b>CAPTCHA Kick:</b> User <code>{user_id}</code> was kicked for not completing the CAPTCHA in time.",
                                            parse_mode="HTML"
                                        )
                                    except Exception:
                                        pass
                                except Exception as e:
                                    logger.error(f"CAPTCHA kick failed for {user_id}: {e}")

                            elif mute_secs and elapsed >= mute_secs:
                                # Auto-unmute even if captcha not solved
                                try:
                                    self.bot.restrict_chat_member(
                                        chat_id, user_id,
                                        permissions=telebot.types.ChatPermissions(
                                            can_send_messages=True, can_send_audios=True,
                                            can_send_documents=True, can_send_photos=True,
                                            can_send_videos=True, can_send_video_notes=True,
                                            can_send_voice_notes=True, can_send_polls=True,
                                            can_send_other_messages=True, can_add_web_page_previews=True
                                        )
                                    )
                                    db.remove_pending_captcha(chat_id, user_id)
                                    db.log_event(f"🔊 CAPTCHA mute timeout auto-unmute: {user_id} in {chat_id}")
                                    try:
                                        self.bot.send_message(
                                            chat_id,
                                            f"🔊 <b>CAPTCHA Timeout:</b> User <code>{user_id}</code> was automatically unmuted after the CAPTCHA mute period expired.",
                                            parse_mode="HTML"
                                        )
                                    except Exception:
                                        pass
                                except Exception as e:
                                    logger.error(f"CAPTCHA auto-unmute failed for {user_id}: {e}")
                        except Exception as e:
                            logger.error(f"CAPTCHA pending check error: {e}")
                except Exception as e:
                    logger.error(f"CAPTCHA scheduler error: {e}")

                # Run scheduler every 30 seconds (interruptible by stop_bot)
                stop_event.wait(30)
            except Exception as e:
                logger.error(f"Scheduler error: {e}")
                stop_event.wait(30)
        logger.info("Auto-unmute scheduler stopped.")

    def stop_bot(self):
        with self._lifecycle_lock:
            logger.info("Stopping bot...")
            self._stop_event.set()
            self._scheduler_stop.set()
            if self.bot:
                try:
                    self.bot.stop_polling()
                except Exception:
                    pass

            if self.thread and self.thread.is_alive():
                # telebot's poller may be blocked inside a long-poll network call,
                # so give it enough time to fully release getUpdates before a restart.
                self.thread.join(timeout=15)

            # Scheduler sleeps via an interruptible Event.wait(), so it exits
            # promptly — no leaked thread and no duplicate auto-unban messages.
            if self.scheduler_thread and self.scheduler_thread.is_alive():
                self.scheduler_thread.join(timeout=10)

            self.bot = None
            self.thread = None
            self.scheduler_thread = None
            logger.info("Bot stopped.")
            return True

    def restart_bot(self):
        logger.info("Restarting bot...")
        with self._lifecycle_lock:
            self.stop_bot()
            time.sleep(1)
            config = db.get_config()
            token = config.get("bot_token", "").strip() or os.environ.get("BOT_TOKEN", "").strip()
            if not token or not config.get("is_running", False):
                return False
            return self._start_bot_locked(token)


bot_manager = BotManager()

