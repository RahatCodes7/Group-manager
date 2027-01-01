"""Safe, actionable messages for common Telegram and service errors."""
import logging
import re

logger = logging.getLogger(__name__)


def telegram_retry_after(error, default=5):
    """Seconds to wait before retrying a Telegram 429, or None if not a 429.

    Telebot's ApiException carries the server response in different
    shapes across versions (``error_code``/``result_json`` in some,
    ``result`` in others), so every known carrier is checked, plus
    the human-readable "retry after N" text.
    """
    text = str(error)
    if getattr(error, "error_code", None) != 429 and "429" not in text \
            and "too many requests" not in text.lower() \
            and "retry after" not in text.lower():
        return None
    for carrier in (getattr(error, "result_json", None),
                    getattr(error, "result", None)):
        if isinstance(carrier, dict):
            params = carrier.get("parameters") or {}
            try:
                return max(0, int(params.get("retry_after")))
            except (TypeError, ValueError):
                pass
    match = re.search(r"retry after\s+(\d+)", text, re.IGNORECASE)
    if match:
        return int(match.group(1))
    return default


def friendly_error(error):
    logger.error("Operation failed: %s", error)
    msg = str(error).lower()
    if 'message to delete not found' in msg:
        return "The message could not be found. It may already have been deleted."
    if "message can't be deleted" in msg:
        return "Telegram could not delete this message. Check the bot's Delete Messages permission and the message age."
    if 'message to edit not found' in msg or 'message to pin not found' in msg:
        return "The message could not be found. It may have been deleted or is inaccessible."
    if 'message not modified' in msg:
        return "Nothing changed; the message is already up to date."
    if 'user is an administrator' in msg or "can't demote" in msg or 'user_admin_invalid' in msg:
        return "I can't perform this action on that administrator. Check their admin permissions."
    if any(part in msg for part in ('not enough rights', 'need administrator', 'admin rights', 'have no rights', 'not an administrator', 'bot is not an admin', 'need admin', 'right_forbidden')):
        return "I don't have the required permission. Please check my group admin rights and try again."
    if any(part in msg for part in ('user not found', 'user_id_invalid', 'peer_id_invalid', 'user_id is empty')):
        return "I couldn't find that user. Reply to their message or provide a valid user ID or known @username."
    # Telegram says this when only_if_banned=True is used on a user who is not
    # currently banned. It used to fall through to the generic "Something went
    # wrong", which made a no-op unban look like a real failure.
    # Telegram uses both the prose form and the underscore code.
    if any(part in msg for part in ('user is not banned', 'user_is_not_banned',
                                    'participant_id_invalid')):
        return "That user is not currently banned, so there was nothing to lift."
    if 'not enough rights to restrict' in msg or 'chat_admin_required' in msg:
        return "I need the 'Ban users' admin right to do that. Please grant it and try again."
    if any(part in msg for part in ('bot is not a member', 'bot was kicked', 'bot_kicked')):
        return "I'm no longer a member of this chat. Add me back and check my permissions."
    if 'chat not found' in msg:
        return "I couldn't find the chat. Check the chat ID and make sure I'm a member."
    if any(part in msg for part in ('too many requests', 'retry after', 'flood')):
        return "Telegram is limiting requests right now. Please wait a little and try again."
    if any(part in msg for part in ('timed out', 'timeout', 'connection error', 'connection refused')):
        return "The service could not be reached. Please check the connection and try again later."
    return "Something went wrong. Please try again later; if it continues, contact the bot owner."
