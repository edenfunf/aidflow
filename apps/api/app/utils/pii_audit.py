"""When a ``pii.viewed`` audit event is written.

The console refreshes an open case every few seconds; one event per refresh
buried the trail under thousands of identical rows. The first view of a case
or report by a person is always recorded, and again every ``WINDOW_SECONDS``
for as long as they keep it open — so the log still answers "who had this
personal data on screen, and from when to when", to within that window.

In memory (one API instance): a restart only means the next view is recorded
again.
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict

WINDOW_SECONDS = 600.0
_CAPACITY = 20_000

_seen: OrderedDict[tuple[str, str, str], float] = OrderedDict()
_lock = threading.Lock()


def should_record(principal, kind: str, object_id: uuid.UUID | str, now: float | None = None) -> bool:
    who = str(principal.user_id) if getattr(principal, "user_id", None) else f"{principal.kind}:{principal.name}"
    key = (who, kind, str(object_id))
    now = time.monotonic() if now is None else now
    with _lock:
        last = _seen.get(key)
        if last is not None and now - last < WINDOW_SECONDS:
            return False
        _seen[key] = now
        _seen.move_to_end(key)
        while len(_seen) > _CAPACITY:
            _seen.popitem(last=False)
        return True


def reset() -> None:
    with _lock:
        _seen.clear()
