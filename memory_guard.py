"""Small helpers that keep long-running in-memory state bounded.

The bot keeps several hot-path dictionaries keyed by (chat_id, user_id) —
anti-spam timestamps, keyword-alert cooldowns, ranking flood windows, purge
history. Entries used to be dropped only when the *same* key was touched
again, so every user who ever spoke in any group stayed allocated for the
lifetime of the process (a slow leak on a busy bot, and unbounded on many
groups).

`BoundDict` is a drop-in dict that sweeps expired entries and enforces a hard
cap on the number of keys. `BoundedDequeMap` bounds dict->deque structures
the same way. Both are lock-guarded (RLock): handlers run in telebot's
thread pool, and sweeps mutate entries while other threads read.
`BoundDict` additionally expires entries on read, so a key stays readable
for exactly `ttl` seconds after its last write even when no
write-triggered sweep happens in between.
"""
import collections
import threading
import time as _time


class BoundDict(dict):
    """A dict that forgets: per-key TTL plus an LRU-ish size cap.

    Thread-safe (RLock). With `ttl` set, expired keys are removed lazily
    on read (get/__getitem__/__contains__) as well as by the periodic
    write-triggered sweep.
    """

    def __init__(self, max_keys=10000, ttl=None, sweep_interval=60.0):
        super().__init__()
        self.max_keys = int(max_keys)
        self.ttl = ttl                      # seconds, or None for "no TTL"
        self.sweep_interval = float(sweep_interval)
        self._stamps = {}                   # key -> last write time
        self._last_sweep = _time.time()
        self._lock = threading.RLock()

    # -- internal (call with _lock held) --------------------------------
    def _is_expired(self, key, now):
        if not self.ttl:
            return False
        ts = self._stamps.get(key)
        return ts is not None and ts <= now - self.ttl

    def _drop(self, key):
        self._stamps.pop(key, None)
        dict.pop(self, key, None)

    def _maybe_sweep(self, now):
        if now - self._last_sweep < self.sweep_interval:
            return
        self._last_sweep = now
        if self.ttl:
            cutoff = now - self.ttl
            for k, ts in list(self._stamps.items()):
                if ts <= cutoff:
                    self._drop(k)
        # Hard cap: drop the oldest entries by write time.
        if len(self) > self.max_keys:
            overflow = len(self) - self.max_keys
            oldest = sorted(self._stamps.items(), key=lambda kv: kv[1])[:overflow]
            for k, _ts in oldest:
                self._drop(k)

    # -- dict API ---------------------------------------------------------
    def __setitem__(self, key, value):
        with self._lock:
            now = _time.time()
            super().__setitem__(key, value)
            self._stamps[key] = now
            self._maybe_sweep(now)

    def __getitem__(self, key):
        with self._lock:
            if dict.__contains__(self, key) and self._is_expired(key, _time.time()):
                self._drop(key)
            return dict.__getitem__(self, key)

    def get(self, key, default=None):
        with self._lock:
            if dict.__contains__(self, key) and self._is_expired(key, _time.time()):
                self._drop(key)
                return default
            return dict.get(self, key, default)

    def __contains__(self, key):
        with self._lock:
            if dict.__contains__(self, key) and self._is_expired(key, _time.time()):
                self._drop(key)
                return False
            return dict.__contains__(self, key)

    def setdefault(self, key, default=None):
        with self._lock:
            if key in self:
                return self[key]
            self[key] = default
            return default

    def pop(self, key, *args):
        with self._lock:
            self._stamps.pop(key, None)
            return dict.pop(self, key, *args)

    def clear(self):
        with self._lock:
            super().clear()
            self._stamps.clear()


class BoundedDequeMap(dict):
    """dict -> deque with a hard key cap and idle-key eviction.

    Values are `collections.deque(maxlen=...)`, which already cap themselves;
    this bounds the number of *keys* so a bot that has seen a million users
    does not keep a million empty deque objects alive. Thread-safe (RLock);
    the deques returned by __missing__ may be appended to outside the lock
    (deque.append is atomic).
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
        self._lock = threading.RLock()

    def __missing__(self, key):
        with self._lock:
            dq = collections.deque(maxlen=self.maxlen)
            dict.__setitem__(self, key, dq)
            self._stamps[key] = _time.time()
            # Sweep AFTER inserting, and never evict the key we just created.
            self._maybe_sweep(_time.time(), keep=key)
            return dq

    def __setitem__(self, key, value):
        with self._lock:
            dict.__setitem__(self, key, value)
            self._stamps[key] = _time.time()
            self._maybe_sweep(_time.time(), keep=key)

    def touch(self, key):
        with self._lock:
            self._stamps[key] = _time.time()

    # -- internal (call with _lock held) ----------------------------------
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
        with self._lock:
            self._stamps.pop(key, None)
            return dict.pop(self, key, *args)

    def clear(self):
        with self._lock:
            super().clear()
            self._stamps.clear()
