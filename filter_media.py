"""Serialization and delivery of Telegram auto-reply filter content."""

# GIFs may also have a document representation, so check animation first.
_MEDIA_TYPES = (
    ("photo", "photo", True),
    ("sticker", "sticker", False),
    ("animation", "gif", True),
    ("video", "video", True),
    ("voice", "voice", True),
    ("audio", "audio", True),
    ("video_note", "video_note", False),
    ("document", "document", True),
)


def serialize_filter(message):
    """Return storable filter data, or None for unsupported messages."""
    if getattr(message, "text", None):
        return {"type": "text", "text": message.text}
    for attribute, filter_type, has_caption in _MEDIA_TYPES:
        media = getattr(message, attribute, None)
        if media:
            if attribute == "photo":
                media = media[-1]
            data = {"type": filter_type, "file_id": media.file_id}
            if has_caption:
                data["caption"] = getattr(message, "caption", None) or ""
            return data
    return None


def send_filter(bot, message, data):
    """Send a stored filter as a reply, including legacy filter records."""
    filter_type = data.get("type")
    if filter_type == "text":
        return bot.reply_to(message, data.get("text"))
    methods = {
        "photo": ("send_photo", True),
        "sticker": ("send_sticker", False),
        "gif": ("send_animation", True),
        "video": ("send_video", True),
        "voice": ("send_voice", True),
        "audio": ("send_audio", True),
        "video_note": ("send_video_note", False),
        "document": ("send_document", True),
    }
    if filter_type not in methods:
        return None
    method, has_caption = methods[filter_type]
    kwargs = {"reply_to_message_id": message.message_id}
    if has_caption:
        kwargs["caption"] = data.get("caption")
    return getattr(bot, method)(message.chat.id, data.get("file_id"), **kwargs)
