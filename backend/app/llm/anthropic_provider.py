"""Anthropic Claude implementation of the LLMProvider port (official ``anthropic`` SDK).

- Streaming for every call (long outputs never hit HTTP timeouts); the final message
  comes from ``get_final_message()``.
- Thinking is always on for claude-opus-5-5; depth is set with ``output_config.effort``.
  No sampling parameters are sent (temperature/top_p are rejected by current models).
- ``json_schema`` requests use structured outputs (``output_config.format``), which
  guarantee valid JSON matching the schema.
- The static system prompt is marked cacheable.
- Server-side refusal fallbacks (beta) are enabled by default: if the model declines,
  the API re-runs the request on a fallback model inside the same call. A switch is
  surfaced as a ``Restart`` event so callers discard the declined partial output.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import anthropic

from app.ports.llm import (
    Completed,
    LLMError,
    LLMEvent,
    LLMRequest,
    LLMResult,
    LLMUsage,
    Restart,
    TextDelta,
)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Same policy as the SDK's own retries: timeouts, conflicts, rate limits, 5xx (incl. 529).
_RETRYABLE_STATUS = frozenset({408, 409, 429})


class AnthropicProvider:
    def __init__(
        self,
        *,
        model: str,
        effort: str,
        max_tokens: int,
        refusal_fallback: bool,
        api_key: str | None = None,
        timeout_s: float = 180.0,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._fallback = refusal_fallback
        # api_key=None lets the SDK resolve credentials from the environment.
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout_s, max_retries=2
        )

    @property
    def model_id(self) -> str:
        return self._model

    def _params(self, request: LLMRequest) -> dict[str, Any]:
        output_config: dict[str, Any] = {"effort": self._effort}
        if request.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.json_schema}
        params: dict[str, Any] = {
            "model": self._model,
            "max_tokens": request.max_tokens or self._max_tokens,
            "system": [
                {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "output_config": output_config,
        }
        if self._fallback:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        started = time.perf_counter()
        params = self._params(request)
        messages_api = self._client.beta.messages if self._fallback else self._client.messages
        try:
            async with messages_api.stream(**params) as stream:
                async for event in stream:
                    if (
                        event.type == "content_block_start"
                        and getattr(event.content_block, "type", None) == "fallback"
                    ):
                        yield Restart()
                    elif event.type == "content_block_delta":
                        text = getattr(event.delta, "text", None)
                        if getattr(event.delta, "type", None) == "text_delta" and text:
                            yield TextDelta(text)
                final = await stream.get_final_message()
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise LLMError(
                f"LLM provider unreachable: {type(exc).__name__}", retryable=True
            ) from exc
        except anthropic.APIStatusError as exc:
            retryable = exc.status_code in _RETRYABLE_STATUS or exc.status_code >= 500
            raise LLMError(
                f"LLM request failed: {type(exc).__name__}",
                retryable=retryable,
                status_code=exc.status_code,
            ) from exc
        yield Completed(_to_result(final, started))

    async def complete(self, request: LLMRequest) -> LLMResult:
        result: LLMResult | None = None
        async for event in self.stream(request):
            if isinstance(event, Completed):
                result = event.result
        assert result is not None
        return result


def _to_result(message: Any, started: float) -> LLMResult:
    # Only text produced after the last fallback switch belongs to the final answer.
    parts: list[str] = []
    for block in message.content:
        if block.type == "fallback":
            parts = []
        elif block.type == "text":
            parts.append(block.text)
    usage = message.usage
    category = None
    if message.stop_reason == "refusal" and getattr(message, "stop_details", None) is not None:
        category = getattr(message.stop_details, "category", None)
    return LLMResult(
        text="".join(parts),
        model=message.model,
        usage=LLMUsage(
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", None) or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", None) or 0,
        ),
        stop_reason=message.stop_reason,
        latency_ms=round((time.perf_counter() - started) * 1000),
        refusal_category=category,
    )
