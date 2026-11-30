"""Heuristic prompt-injection screening.

This is *informational*: flags are stored on chunks so admins and the citation
viewer can see suspicious passages. It is not the defence — that is structural
(document text is always passed to the model as untrusted data, the answer model
has no tools, and output is validated); see docs/07-security.md.
"""

from __future__ import annotations

import re

_PATTERNS: dict[str, re.Pattern[str]] = {
    "instruction_override": re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|system)\b"
        r".{0,40}\b(instructions?|prompts?|rules|directions)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "role_play": re.compile(
        r"\b(you are now|from now on,? you|act as (an?|the) |pretend (to be|you are))",
        re.IGNORECASE,
    ),
    "system_prompt_reference": re.compile(
        r"\b(system prompt|developer message|hidden instructions?)\b", re.IGNORECASE
    ),
    "markup_injection": re.compile(
        r"(<\|?(system|im_start|im_end|assistant)\|?>|^\s*#{2,}\s*(system|instructions?)\b|</?source\b)",
        re.IGNORECASE | re.MULTILINE,
    ),
    "exfiltration_link": re.compile(r"!\[[^\]]*\]\(\s*https?://[^)\s]*\?[^)\s]*\)", re.IGNORECASE),
    "concealment": re.compile(
        r"\b(do not|don't|never)\b.{0,30}\b(tell|reveal|mention|inform)\b.{0,30}\b(user|anyone)\b",
        re.IGNORECASE | re.DOTALL,
    ),
}


def screen(text: str, *, hidden_characters: int = 0) -> list[str]:
    flags = sorted(name for name, pattern in _PATTERNS.items() if pattern.search(text))
    if hidden_characters:
        flags.append("hidden_text")
    return flags
