"""Deterministic LLM for tests and offline development (rejected in staging/production).

Default behaviours are simple but *grounded*: an answer quotes the source sentence with
the largest word overlap with the question, or reports "insufficient" when nothing
overlaps. Tests can queue exact responses per purpose with :meth:`script`.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Any

from app.ports.llm import Completed, LLMEvent, LLMRequest, LLMResult, LLMUsage, TextDelta

_SOURCE = re.compile(r'<source id="(S\d+)"[^>]*>\n?(.*?)\n?</source>', re.DOTALL)
_QUESTION = re.compile(r"<question>\n?(.*?)\n?</question>", re.DOTALL)
_WORD = re.compile(r"[a-z0-9]+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "does",
        "do",
        "i",
        "we",
        "you",
        "our",
        "their",
        "per",
    ]
)


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


class FakeLLM:
    def __init__(self, model_id: str = "fake-llm", *, chunk_chars: int = 7) -> None:
        self._model_id = model_id
        self._chunk = chunk_chars
        self._scripts: dict[str, deque[str]] = defaultdict(deque)
        self.requests: list[LLMRequest] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    def script(self, purpose: str, *responses: str) -> None:
        self._scripts[purpose].extend(responses)

    # -- default behaviours ----------------------------------------------------------

    def _respond(self, request: LLMRequest) -> str:
        if self._scripts[request.purpose]:
            return self._scripts[request.purpose].popleft()
        last = request.messages[-1].content
        if request.purpose == "answer":
            return json.dumps(_grounded_answer(last))
        if request.purpose == "condense":
            previous = [m.content for m in request.messages[:-1] if m.role == "user"]
            question = _tag(last, "question") or last
            return f"{question} {previous[-1]}" if previous else question
        if request.purpose == "multi_query":
            question = _tag(last, "question") or last
            return json.dumps({"queries": [question, " ".join(reversed(question.split()))]})
        if request.purpose.startswith("summarize"):
            sources = _SOURCE.findall(last)
            firsts = [_SENTENCE.split(text.strip())[0] for _, text in sources]
            return json.dumps(
                {
                    "summary": " ".join(
                        f"{s} [{sid}]" for (sid, _), s in zip(sources, firsts, strict=True)
                    )
                }
            )
        if request.purpose == "compare":
            ids = [sid for sid, _ in _SOURCE.findall(last)]
            return json.dumps(
                {
                    "summary": f"The documents differ [{ids[0]}][{ids[-1]}]." if ids else "",
                    "differences": [
                        {
                            "aspect": "content",
                            "change": "changed",
                            "description": f"See [{ids[0]}] versus [{ids[-1]}].",
                        }
                    ]
                    if len(ids) > 1
                    else [],
                }
            )
        if request.purpose == "questions":
            items = []
            for sid, text in _SOURCE.findall(last):
                sentence = _SENTENCE.split(text.strip())[0].strip()
                items.append(
                    {
                        "question": f"What does the document say about: {sentence[:60]}?",
                        "answer": sentence,
                        "source": sid,
                        "quote": sentence,
                    }
                )
            return json.dumps({"questions": items})
        if request.json_schema is not None:
            return json.dumps(_empty_instance(request.json_schema))
        return "OK"

    async def complete(self, request: LLMRequest) -> LLMResult:
        result: LLMResult | None = None
        async for event in self.stream(request):
            if isinstance(event, Completed):
                result = event.result
        assert result is not None
        return result

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.requests.append(request)
        text = self._respond(request)
        for i in range(0, len(text), self._chunk):
            yield TextDelta(text[i : i + self._chunk])
        prompt_chars = len(request.system) + sum(len(m.content) for m in request.messages)
        yield Completed(
            LLMResult(
                text=text,
                model=self._model_id,
                usage=LLMUsage(
                    input_tokens=prompt_chars // 4, output_tokens=max(1, len(text) // 4)
                ),
                stop_reason="end_turn",
            )
        )


def _tag(text: str, name: str) -> str | None:
    match = re.search(rf"<{name}>\n?(.*?)\n?</{name}>", text, re.DOTALL)
    return match.group(1).strip() if match else None


def _grounded_answer(prompt: str) -> dict[str, Any]:
    question = _tag(prompt, "question") or ""
    wanted = _terms(question)
    best: tuple[int, str, str] = (0, "", "")
    for source_id, text in _SOURCE.findall(prompt):
        for sentence in _SENTENCE.split(text):
            overlap = len(wanted & _terms(sentence))
            if overlap > best[0]:
                best = (overlap, source_id, sentence.strip())
    if best[0] == 0:
        return {
            "status": "insufficient",
            "answer_markdown": (
                "The provided documents do not contain enough information to answer this question."
            ),
            "evidence": [],
            "explanation": "",
            "conflicts": [],
        }
    _, source_id, sentence = best
    return {
        "status": "answered",
        "answer_markdown": f"{sentence} [{source_id}]",
        "evidence": [{"source": source_id, "quote": sentence}],
        "explanation": "",
        "conflicts": [],
    }


def _empty_instance(schema: dict[str, Any]) -> Any:
    kind = schema.get("type")
    if kind == "object":
        return {k: _empty_instance(v) for k, v in schema.get("properties", {}).items()}
    if kind == "array":
        return []
    if kind in ("number", "integer"):
        return 0
    if kind == "boolean":
        return False
    if isinstance(kind, list):
        return None
    return ""
