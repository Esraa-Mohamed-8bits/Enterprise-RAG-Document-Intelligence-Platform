"""Incremental extraction of one string field from a streamed JSON object.

The answer is generated as schema-constrained JSON whose first text field is
``answer_markdown``. To stream it to the user token by token we decode that field's
string value as the JSON arrives, handling escapes split across chunks. Only the
top-level field is extracted; nested objects are skipped correctly.
"""

from __future__ import annotations

import json


class JsonFieldStreamer:
    def __init__(self, field: str) -> None:
        self.field = field
        self._buffer = ""
        self._pos = 0
        self._depth = 0
        self._state = "scan"  # scan | key | after_key | value | done
        self._in_string = False
        self._escape = False
        self._key_chars: list[str] = []
        self._pending_escape = ""

    def feed(self, chunk: str) -> str:
        """Add raw JSON text; return newly decoded characters of the target field."""
        self._buffer += chunk
        out: list[str] = []
        while self._pos < len(self._buffer) and self._state != "done":
            ch = self._buffer[self._pos]
            if self._state == "value":
                decoded = self._value_char(ch)
                if decoded is None:  # need more input to finish an escape sequence
                    break
                out.append(decoded)
                continue
            self._pos += 1
            if self._state == "after_key":
                if ch == ":":
                    continue
                if ch == '"':
                    self._state = "value"
                    continue
                if not ch.isspace():  # target field is not a string: give up quietly
                    self._state = "done"
                continue
            self._structural(ch)
        return "".join(out)

    def _structural(self, ch: str) -> None:
        if self._in_string:
            if self._escape:
                self._escape = False
            elif ch == "\\":
                self._escape = True
            elif ch == '"':
                self._in_string = False
                if self._state == "key":
                    key = "".join(self._key_chars)
                    self._state = "after_key" if key == self.field and self._depth == 1 else "scan"
                    return
            if self._state == "key":
                self._key_chars.append(ch)
            return
        if ch == '"':
            self._in_string = True
            # A string directly inside the top-level object in key position.
            self._state = "key" if self._depth == 1 and self._expect_key() else "scan"
            self._key_chars = []
        elif ch in "{[":
            self._depth += 1
        elif ch in "}]":
            self._depth -= 1

    def _expect_key(self) -> bool:
        """True if the previous significant character opens or separates object members."""
        i = self._pos - 2
        while i >= 0 and self._buffer[i].isspace():
            i -= 1
        return i >= 0 and self._buffer[i] in "{,"

    def _value_char(self, ch: str) -> str | None:
        if ch == "\\":
            # Escapes: \" \\ \/ \b \f \n \r \t or \uXXXX (possibly a surrogate pair).
            end = self._pos + 2
            if end > len(self._buffer):
                return None
            if self._buffer[self._pos + 1] == "u":
                end = self._pos + 6
                if end > len(self._buffer):
                    return None
                code = int(self._buffer[self._pos + 2 : end], 16)
                if 0xD800 <= code <= 0xDBFF:  # high surrogate: need the low one too
                    end = self._pos + 12
                    if end > len(self._buffer):
                        return None
            decoded: str = json.loads('"' + self._buffer[self._pos : end] + '"')
            self._pos = end
            return decoded
        self._pos += 1
        if ch == '"':
            self._state = "done"
            return ""
        return ch

    @property
    def done(self) -> bool:
        return self._state == "done"
