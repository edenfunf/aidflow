"""One place that decides what may be written to a log line.

Anything that started outside this process — a request path or method, a LINE
source id, a host name taken from a configured URL, the text of an upstream
error — goes through ``log_safe`` first: control characters (CR, LF, NUL, the
C1 range and the Unicode line / paragraph separators) become ``?`` so a value
can never start a second, forged log line, and the value is cut to a bounded
length so it cannot flood the log either.

``error_trace`` is the same rule for an unexpected exception. A plain traceback
prints the exception's text as it is, and that text can quote what a citizen or
an attacker submitted (PostgreSQL's DETAIL line prints the whole failing row),
line breaks included. ``error_trace`` keeps what a developer needs — class,
first line of the text, file, line and function of every frame — on one line
(``text=False`` leaves the exception's text out altogether).
"""
from __future__ import annotations

import os
import re
import traceback

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def log_safe(value: object, limit: int = 200) -> str:
    return _CONTROL_CHARS.sub("?", str(value))[:limit]


def _one_error(exc: BaseException, text: bool) -> str:
    first_line = (str(exc).splitlines() or [""])[0] if text else "(text withheld)"
    frames = traceback.extract_tb(exc.__traceback__)
    where = " > ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in frames[-12:])
    return f"{type(exc).__name__}: {log_safe(first_line)} [{log_safe(where, 1200)}]"


def error_trace(exc: BaseException, *, text: bool = True) -> str:
    """One line for an unexpected exception and (up to three of) its causes."""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(parts) < 4:
        seen.add(id(current))
        parts.append(_one_error(current, text))
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return " <- caused by ".join(parts)
