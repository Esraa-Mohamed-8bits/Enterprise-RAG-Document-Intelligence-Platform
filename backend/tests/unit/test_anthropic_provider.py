"""AnthropicProvider against the real SDK with a mocked HTTP transport (no network, no key)."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx2
import pytest

from app.llm.anthropic_provider import FALLBACK_BETA, AnthropicProvider
from app.ports.llm import Completed, LLMError, LLMMessage, LLMRequest, Restart, TextDelta


def _sse(events: list[dict[str, Any]]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _message_events(
    blocks: list[dict[str, Any]],
    *,
    stop_reason: str = "end_turn",
    stop_details: dict[str, Any] | None = None,
    model: str = "claude-opus-5-5",
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [{
        "type": "message_start",
        "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
                    "stop_reason": None, "stop_sequence": None,
                    "usage": {"input_tokens": 1200, "output_tokens": 1, "cache_read_input_tokens": 800,
                              "cache_creation_input_tokens": 0}},
    }]  # fmt: skip
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            events.append(
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {"type": "text", "text": ""},
                }
            )
            for piece in block["pieces"]:
                events.append(
                    {
                        "type": "content_block_delta",
                        "index": index,
                        "delta": {"type": "text_delta", "text": piece},
                    }
                )
        else:
            events.append(
                {"type": "content_block_start", "index": index, "content_block": block["raw"]}
            )
        events.append({"type": "content_block_stop", "index": index})
    delta: dict[str, Any] = {"stop_reason": stop_reason, "stop_sequence": None}
    if stop_details is not None:
        delta["stop_details"] = stop_details
    events += [
        {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 345}},
        {"type": "message_stop"},
    ]
    return events


def _provider(
    events: list[dict[str, Any]] | None = None,
    *,
    status: int = 200,
    fallback: bool = True,
    captured: list[httpx2.Request] | None = None,
) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if captured is not None:
            captured.append(request)
        if status != 200:
            return httpx2.Response(
                status, json={"type": "error", "error": {"type": "api_error", "message": "x"}}
            )
        return httpx2.Response(
            200, content=_sse(events or []), headers={"content-type": "text/event-stream"}
        )

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicProvider(model="claude-opus-5-5", effort="medium", max_tokens=32000,
                             refusal_fallback=fallback, client=client)  # fmt: skip


REQUEST = LLMRequest(
    system="Rules.", messages=[LLMMessage("user", "Question?")], purpose="answer",
    json_schema={"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False},
)  # fmt: skip


async def test_request_shape_and_streaming() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        _message_events([{"type": "text", "pieces": ['{"a": "hel', 'lo"}']}]), captured=captured
    )
    events = [e async for e in provider.stream(REQUEST)]

    assert [e.text for e in events if isinstance(e, TextDelta)] == ['{"a": "hel', 'lo"}']
    result = events[-1].result  # type: ignore[union-attr]
    assert isinstance(events[-1], Completed)
    assert result.text == '{"a": "hello"}' and result.model == "claude-opus-5-5"
    assert (
        result.usage.input_tokens,
        result.usage.output_tokens,
        result.usage.cache_read_input_tokens,
    ) == (1200, 345, 800)
    assert result.stop_reason == "end_turn" and not result.refused

    body = json.loads(captured[0].content)
    assert (
        body["model"] == "claude-opus-5-5"
        and body["max_tokens"] == 32000
        and body["stream"] is True
    )
    assert body["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": REQUEST.json_schema},
    }
    assert body["system"] == [
        {"type": "text", "text": "Rules.", "cache_control": {"type": "ephemeral"}}
    ]
    assert body["messages"] == [{"role": "user", "content": "Question?"}]
    assert body["fallbacks"] == "default"
    assert FALLBACK_BETA in captured[0].headers["anthropic-beta"]
    for forbidden in ("temperature", "top_p", "top_k", "thinking"):
        assert forbidden not in body  # thinking is adaptive by default on this model


async def test_without_fallback_uses_stable_endpoint() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        _message_events([{"type": "text", "pieces": ["ok"]}]), fallback=False, captured=captured
    )
    await provider.complete(
        LLMRequest(system="s", messages=[LLMMessage("user", "q")], purpose="condense")
    )
    body = json.loads(captured[0].content)
    assert "fallbacks" not in body and "anthropic-beta" not in captured[0].headers
    assert "format" not in body["output_config"]


async def test_refusal_is_reported() -> None:
    provider = _provider(_message_events([{"type": "text", "pieces": []}], stop_reason="refusal",
                                         stop_details={"type": "refusal", "category": "cyber", "explanation": "x"}))  # fmt: skip
    result = await provider.complete(REQUEST)
    assert result.refused and result.refusal_category == "cyber" and result.text == ""


async def test_fallback_switch_discards_declined_text() -> None:
    blocks: list[dict[str, Any]] = [
        {"type": "text", "pieces": ['{"a": "partial']},
        {
            "type": "fallback",
            "raw": {
                "type": "fallback",
                "from": {"model": "claude-opus-5-5"},
                "to": {"model": "claude-opus-4-8"},
            },
        },
        {"type": "text", "pieces": ['{"a": "final"}']},
    ]
    provider = _provider(_message_events(blocks, model="claude-opus-4-8"))
    events = [e async for e in provider.stream(REQUEST)]
    assert any(isinstance(e, Restart) for e in events)
    result = events[-1].result  # type: ignore[union-attr]
    assert result.text == '{"a": "final"}' and result.model == "claude-opus-4-8"


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (529, True), (500, True), (400, False), (401, False)]
)
async def test_errors_are_classified(status: int, retryable: bool) -> None:
    with pytest.raises(LLMError) as exc:
        await _provider(status=status).complete(REQUEST)
    assert exc.value.retryable is retryable
