"""Small helpers that keep long-running in-memory state bounded.

The bot keeps several hot-path dictionaries keyed by (chat_id, user_id) —
anti-spam timestamps, keyword-alert cooldowns, ranking flood windows, purge
history. Entries used to be dropped only when the *same* key was touched
again, so every user who ever spoke in any group stayed allocated for the
lifetime of the process (a slow leak on a busy bot, and unbounded on many
groups).

`BoundDict` is a drop-in dict that sweeps expired entries and enforces a hard
cap on the number of keys. It is deliberately simple and lock-free: callers
already mutate these structures from the single telebot polling thread.
"""
import collections
import time as _time


class BoundDict(dict):
    """A dict that forgets: per-key TTL plus an LRU-ish size cap."""

    def __init__(self, max_keys=10000, ttl=None, sweep_interval=60.0):
        super().__init__()
        self.max_keys = int(max_keys)
        self.ttl = ttl                      # seconds, or None for "no TTL"
        self.sweep_interval = float(sweep_interval)
        self._stamps = {}                   # key -> last write time
        self._last_sweep = _time.time()

    # -- internal -------------------------------------------------
    def _maybe_sweep(self, now):
        if now - self._last_sweep < self.sweep_interval:
            return
        self._last_sweep = now
        if self.ttl:
            cutoff = now - self.ttl
            for k, ts in list(self._stamps.items()):
                if ts <= cutoff:
                    self._stamps.pop(k, None)
                    dict.pop(self, k, None)
        # Hard cap: drop the oldest entries by write time.
        if len(self) > self.max_keys:
            overflow = len(self) - self.max_keys
            oldest = sorted(self._stamps.items(), key=lambda kv: kv[1])[:overflow]
            for k, _ts in oldest:
                self._stamps.pop(k, None)
                dict.pop(self, k, None)

    # -- dict API -------------------------------------------------
    def __setitem__(self, key, value):
        now = _time.time()
        super().__setitem__(key, value)
        self._stamps[key] = now
        self._maybe_sweep(now)

    def setdefault(self, key, default=None):
        if key in self:
            return self[key]
        self[key] = default
        return default

    def pop(self, key, *args):
        self._stamps.pop(key, None)
        return dict.pop(self, key, *args)

    def clear(self):
        super().clear()
        self._stamps.clear()


class BoundedDequeMap(dict):
    """dict -> deque with a hard key cap and idle-key eviction.

    Values are `collections.deque(maxlen=...)`, which already cap themselves;
    this bounds the number of *keys* so a bot that has seen a million users
    does not keep a million empty deque objects alive.
    """

    def __init__(self, max_keys=10000, maxlen=64, idle_seconds=3600,
                 sweep_interval=300.0):
        super().__init__()
        self.max_keys = int(max_keys)
        self.maxlen = maxlen
        self.idle_seconds = idle_seconds
        self.sweep_interval = float(sweep_interval)
        self._stamps = {}
        self._last_sweep = _time.time()

    def __missing__(self, key):
        dq = collections.deque(maxlen=self.maxlen)
        dict.__setitem__(self, key, dq)
        self._stamps[key] = _time.time()
        # Sweep AFTER inserting, and never evict the key we just created.
        self._maybe_sweep(_time.time(), keep=key)
        return dq

    def touch(self, key):
        self._stamps[key] = _time.time()

    def _maybe_sweep(self, now, keep=None):
        if now - self._last_sweep < self.sweep_interval:
            return
        self._last_sweep = now
        cutoff = now - self.idle_seconds
        for k in [k for k, ts in self._stamps.items()
                  if ts <= cutoff and k != keep]:
            self._stamps.pop(k, None)
            dict.pop(self, k, None)
        if len(self) > self.max_keys:
            overflow = len(self) - self.max_keys
            candidates = [(k, ts) for k, ts in self._stamps.items() if k != keep]
            for k, _ts in sorted(candidates, key=lambda kv: kv[1])[:overflow]:
                self._stamps.pop(k, None)
                dict.pop(self, k, None)

    def pop(self, key, *args):
        self._stamps.pop(key, None)
        return dict.pop(self, key, *args)

    def clear(self):
        super().clear()
        self._stamps.clear()
