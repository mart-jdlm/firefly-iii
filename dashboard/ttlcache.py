"""TTL cache shared by the API answers."""

import threading
import time


CACHE_SECONDS = 300

# Searches, date ranges and price histories each make their own key: past this many keys, the ones
# used least recently are forgotten, so a long-running server does not grow without end.
MAX_KEYS = 400

# Past the TTL, a value younger than this is still answered at once while a background thread
# rebuilds it (stale-while-revalidate): the page never waits 2-3 s for a 24-month build just
# because it sat idle for five minutes. Values expired on purpose (a write, ?refresh=1) are rebuilt
# before answering, as before.
STALE_SECONDS = 6 * 3600


class Cache:
    """TTL cache with one lock per key: concurrent loads of the same page share one set of API
    calls, but a slow key (Yahoo quotes, a 24-month build) never blocks the others. When Firefly III
    fails, the last value is served instead of an error. With `stale` > 0, a value expired by age
    (not by expire_all/drop) is served at once and rebuilt in the background."""

    def __init__(self, ttl: float, max_keys: int = MAX_KEYS, stale: float = 0):
        self.ttl = ttl
        self.max_keys = max_keys
        self.stale = stale
        self._items: dict[str, tuple[float, object]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._generation = 0  # bumped by expire_all/drop: a background rebuild started before is dropped

    def get(self, key: str, make):
        with self._guard:
            hit = self._items.get(key)
            if hit and time.time() - hit[0] < self.ttl:
                self._items[key] = self._items.pop(key)  # most recently used last
                return hit[1]
            lock = self._locks.setdefault(key, threading.Lock())
            if hit and hit[0] > 0 and time.time() - hit[0] < self.ttl + self.stale:
                if lock.acquire(blocking=False):  # else a rebuild is already running
                    threading.Thread(target=self._rebuild, args=(key, make, lock, self._generation),
                                     daemon=True).start()
                return hit[1]
        with lock:
            with self._guard:
                hit = self._items.get(key)
            if hit and time.time() - hit[0] < self.ttl:
                return hit[1]  # filled while this call waited for the lock
            try:
                value = make()
            except Exception:
                if hit:
                    return hit[1]  # stale rather than an error page
                raise
            with self._guard:
                self._items.pop(key, None)
                self._items[key] = (time.time(), value)
                self._trim()
            return value

    def _rebuild(self, key: str, make, lock: threading.Lock, generation: int) -> None:
        try:
            value = make()
            with self._guard:
                if generation == self._generation:
                    self._items.pop(key, None)
                    self._items[key] = (time.time(), value)
                    self._trim()
        except Exception:
            pass  # the stale value stays; the next request tries again
        finally:
            lock.release()

    def _trim(self) -> None:
        """Forgets the least recently used keys beyond max_keys (called with the guard held)."""
        while len(self._items) > self.max_keys:
            old = next(iter(self._items))
            del self._items[old]
            lock = self._locks.get(old)
            if lock is not None and not lock.locked():
                del self._locks[old]

    def drop(self, key: str) -> None:
        with self._guard:
            for k in [k for k in self._items if k == key or k.startswith(key + ":")]:
                del self._items[k]
            self._generation += 1

    def __len__(self) -> int:
        return len(self._items)

    def expire_all(self) -> None:
        """Marks everything stale but keeps it as a fallback if the next refresh fails."""
        with self._guard:
            self._items = {k: (0.0, v) for k, (_, v) in self._items.items()}
            self._generation += 1


cache = Cache(CACHE_SECONDS, stale=STALE_SECONDS)


def cached(key: str, make):
    return cache.get(key, make)
