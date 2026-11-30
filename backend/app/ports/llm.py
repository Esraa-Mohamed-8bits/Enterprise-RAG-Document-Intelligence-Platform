from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable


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
class LLMRequest:
    """A provider-neutral generation request.

    ``system`` carries operator instructions only. Retrieved document text is always
    passed inside ``messages``, wrapped in delimited, untrusted ``<source>`` blocks
    (see docs/07-security.md). ``json_schema`` requests schema-constrained JSON output.
    ``purpose`` labels the call for usage accounting (answer, condense, summarize...).
    """

    system: str
    messages: Sequence[LLMMessage]
    purpose: str
    max_tokens: int | None = None
    json_schema: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class LLMResult:
    text: str
    model: str
    usage: LLMUsage
    stop_reason: str | None
    latency_ms: int = 0
    refusal_category: str | None = None

    @property
    def refused(self) -> bool:
        return self.stop_reason == "refusal"


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class Restart:
    """Discard text streamed so far: the provider switched model mid-response (e.g. a
    server-side refusal fallback) and will now stream a complete new answer."""


@dataclass(frozen=True, slots=True)
class Completed:
    result: LLMResult


LLMEvent = TextDelta | Restart | Completed


class LLMError(Exception):
    """Provider failure after the SDK's own retries (rate limit, outage, bad request)."""

    def __init__(self, message: str, *, retryable: bool, status_code: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


@runtime_checkable
class LLMProvider(Protocol):
    @property
    def model_id(self) -> str: ...

    async def complete(self, request: LLMRequest) -> LLMResult: ...

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        """Yields ``TextDelta`` (and possibly ``Restart``) events, then one ``Completed``."""
        ...
