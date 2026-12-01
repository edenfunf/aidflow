"""Short-lived in-process cache for the expensive public read models (濫用防護).

GET /v1/public/platforms/{slug}/situation runs about fifteen aggregate
queries and /map serialises thousands of features; both are anonymous and
polled by every open page. Identical requests inside a few seconds are
answered from memory, and only one caller builds a missing entry while the
others wait for it.

Nothing stale is served within this process: every database commit made
through ``SessionLocal`` bumps a generation counter, and an entry is only
valid for the generation it was built in. With several API instances a
change made on another instance shows up after at most PUBLIC_CACHE_SECONDS.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable

from sqlalchemy import event

from app.core.config import settings
from app.db.database import SessionLocal

_MAX_ENTRIES = 128
_STRIPES = 16

_lock = threading.Lock()
_generation = 0
_entries: OrderedDict[Hashable, tuple[float, int, bytes]] = OrderedDict()
_build_locks = [threading.Lock() for _ in range(_STRIPES)]


def invalidate(*_: object) -> None:
    global _generation
    with _lock:
        _generation += 1


event.listen(SessionLocal, "after_commit", invalidate)


def _lookup(key: Hashable, now: float) -> bytes | None:
    hit = _entries.get(key)
    if hit is not None and hit[0] > now and hit[1] == _generation:
        _entries.move_to_end(key)
        return hit[2]
    return None


def get_or_build(key: Hashable, build: Callable[[], bytes]) -> bytes:
    ttl = settings.PUBLIC_CACHE_SECONDS
    if ttl <= 0:
        return build()
    with _lock:
        body = _lookup(key, time.monotonic())
    if body is not None:
        return body
    with _build_locks[hash(key) % _STRIPES]:
        with _lock:
            # another request may have built it while this one waited
            body = _lookup(key, time.monotonic())
            generation = _generation
        if body is not None:
            return body
        body = build()
        with _lock:
            _entries[key] = (time.monotonic() + ttl, generation, body)
            _entries.move_to_end(key)
            while len(_entries) > _MAX_ENTRIES:
                _entries.popitem(last=False)
    return body


def clear() -> None:
    with _lock:
        _entries.clear()
