"""Safe numeric environment parsing.

A typo'd env var (e.g. ADMIN_SESSION_HOURS=720h) used to raise ValueError
at import time and crash the whole process before logging was even set up.
These helpers fall back to the default (with a warning) instead.
"""

import logging
import os

logger = logging.getLogger(__name__)


def env_int(name, default, min_value=None, max_value=None):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        try:
            value = int(float(raw))  # tolerate "720.0"
        except ValueError:
            logger.warning("Invalid integer env %s=%r; using default %s", name, raw, default)
            return default
    if min_value is not None:
        value = max(min_value, value)
    if max_value is not None:
        value = min(max_value, value)
    return value


def env_float(name, default, min_value=None, max_value=None):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Invalid numeric env %s=%r; using default %s", name, raw, default)
        return default
    if min_value is not None:
        value = max(min_value, value)
    if max_value is not None:
        value = min(max_value, value)
    return value
