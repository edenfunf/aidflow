"""Throw-away values for the tests, generated on every run.

No test file holds a string that reads as a password, token or key, so nobody
has to check whether one of them opens anything. Everything here is random per
process and is used only against the test database.
"""
from __future__ import annotations

import secrets
import string

__all__ = ["strong", "wrong", "too_short", "one_class", "opaque", "hex_text", "database_url"]


def strong() -> str:
    """Satisfies the password policy: 15+ characters, upper + lower + symbol."""
    return "Pw-" + secrets.token_urlsafe(12)


def wrong() -> str:
    """A well-formed value that is not the right one."""
    return "No-" + secrets.token_urlsafe(9)


def too_short() -> str:
    """Four characters: below any minimum length the policy can be set to."""
    return secrets.token_urlsafe(3)


def one_class(length: int = 19) -> str:
    """Long enough, but lower-case letters only (fails the two-class rule)."""
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(length))


def opaque(prefix: str = "t") -> str:
    """Stands in for an access token / API key of an upstream service."""
    return f"{prefix}-{secrets.token_hex(8)}"


def hex_text(length: int) -> str:
    """Exactly ``length`` random hexadecimal characters (server-side keys and
    salts of a given length, long enough or deliberately too short)."""
    return secrets.token_hex((length + 1) // 2)[:length]


def database_url(host: str = "db", name: str = "aidflow") -> str:
    """A syntactically valid connection string that is never connected to."""
    return f"postgresql://{'u' + secrets.token_hex(2)}:{secrets.token_hex(6)}@{host}/{name}"
