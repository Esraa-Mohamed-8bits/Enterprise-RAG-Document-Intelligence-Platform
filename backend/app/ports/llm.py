from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class LLMUsage:
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class LLMResult:
    text: str
    model: str
    usage: LLMUsage
    stop_reason: str | None


@runtime_checkable
class LLMProvider(Protocol):
    """Provider-neutral text generation interface.

    ``system`` carries operator instructions only. Retrieved document text is
    always passed inside ``messages`` wrapped in clearly delimited, untrusted
    ``<document>`` blocks (see docs/07-security.md, prompt-injection defences).
    """

    @property
    def model_id(self) -> str: ...

    async def generate(
        self, *, system: str, messages: Sequence[LLMMessage], max_tokens: int
    ) -> LLMResult: ...

    def stream(
        self, *, system: str, messages: Sequence[LLMMessage], max_tokens: int
    ) -> AsyncIterator[str]: ...
