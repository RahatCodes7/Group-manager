"""Shared duration parsing/formatting (were copy-pasted in 3 modules).

Grammar: ``<amount><unit>`` with units m/h/d/w/mn/y (see parse_duration).
``format_seconds`` renders a seconds value back into the same grammar
— it is intentionally lossy for values that are not exact multiples,
matching the previous bot_handlers implementation.
"""

import re

UNITS = {
    'm': (60, 'minute'),
    'h': (3600, 'hour'),
    'd': (86400, 'day'),
    'w': (604800, 'week'),
    'mn': (2592000, 'month'),
    'y': (31536000, 'year'),
}

_PATTERN = re.compile(r'^(\d+)([mhdwny]n?)$')


def parse_duration(duration_str):
    """Parse a duration string to (seconds, display_str) or (None, error)."""
    if duration_str is None:
        return None, "Invalid format. Use: 1m, 1h, 1d, 1w, 1mn, 1y"
    duration_str = str(duration_str).strip().lower()
    match = _PATTERN.match(duration_str)
    if not match:
        return None, "Invalid format. Use: 1m, 1h, 1d, 1w, 1mn, 1y"
    value = int(match.group(1))
    unit = match.group(2)
    if unit not in UNITS:
        return None, f"Unknown unit: {unit}. Use m/h/d/w/mn/y"
    seconds, _display = UNITS[unit]
    return value * seconds, f"{value}{unit}"


def parse_duration_secs(value):
    """Settings-value variant: return seconds or None, tolerating plain
    numbers (int/float/str digits) in addition to '<amount><unit>'."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        secs = int(value)
        return secs if secs > 0 else None
    text = str(value).strip().lower()
    if not text:
        return None
    if text.isdigit():
        secs = int(text)
        return secs if secs > 0 else None
    secs, _disp = parse_duration(text)
    return secs


def format_seconds(seconds):
    """Render seconds as a short duration string ('30mn', '2h', ...)."""
    try:
        seconds = int(seconds or 0)
    except Exception:
        return "disabled"
    if seconds <= 0:
        return "disabled"
    for unit, secs in [('y', 31536000), ('mn', 2592000), ('w', 604800),
                       ('d', 86400), ('h', 3600), ('m', 60)]:
        if seconds % secs == 0 and seconds >= secs:
            return f"{seconds // secs}{unit}"
    return f"{seconds}s"
