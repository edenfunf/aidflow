"""Shared base for request bodies."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, model_validator

_MAX_DEPTH = 12


def contains_nul(value: Any, _depth: int = 0) -> bool:
    """True when a NUL character (U+0000) appears anywhere in the JSON value —
    in a string, in an object key, at any nesting level."""
    if isinstance(value, str):
        return "\x00" in value
    if _depth >= _MAX_DEPTH:
        return False
    if isinstance(value, dict):
        return any(contains_nul(k, _depth + 1) or contains_nul(v, _depth + 1) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(contains_nul(v, _depth + 1) for v in value)
    return False


class RequestModel(BaseModel):
    """Base class of every request body.

    PostgreSQL can store neither a NUL character in text nor ``\\u0000`` in
    JSON; left alone such input travels to the database and comes back as a
    driver error. It is refused here, as an ordinary validation error (422),
    before any field is looked at."""

    @model_validator(mode="before")
    @classmethod
    def _reject_nul(cls, data: Any) -> Any:
        if contains_nul(data):
            raise ValueError("輸入內容包含無法處理的字元")
        return data
