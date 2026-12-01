"""Base class for the refusals this application words itself.

A service raises one of these when a rule of the product says no ("此案件已審核
過", "密碼長度至少 10 個字元"). ``message`` is that fixed wording, written in this
code base for the person using the console or the report form. Routers answer
with ``exc.message`` — never with ``str(exc)`` of an arbitrary exception, whose
text can come from a driver, the operating system or an upstream server.

A message must not repeat what the caller submitted: say which rule failed,
not which value.
"""
from __future__ import annotations


class DomainError(Exception):
    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message
