"""Opaque keyset-pagination cursors."""

from __future__ import annotations

import base64
import json
from typing import Any

from app.core.errors import AppError

MAX_PAGE_SIZE = 200


class InvalidCursorError(AppError):
    code = "bad_request"


def encode_cursor(values: list[Any]) -> str:
    raw = json.dumps(values, separators=(",", ":"), default=str).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str, expected_len: int) -> list[Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursorError("Invalid cursor") from exc
    if not isinstance(values, list) or len(values) != expected_len:
        raise InvalidCursorError("Invalid cursor")
    return values
