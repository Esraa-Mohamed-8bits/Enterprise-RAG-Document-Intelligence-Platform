"""Grounded question answering for a conversation turn.

The workflow is a small explicit state machine (no agent framework, see ADR-007):

    store question → retrieve (condense follow-up, hybrid search, rerank, gate,
    one rewrite-and-retry) → [insufficient → answer without calling the LLM]
    → generate (streamed, schema-constrained JSON) → validate citations → persist

It is exposed as an async generator of events so the API can stream it (SSE) or
collect it into a single JSON response.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answering.streaming import JsonFieldStreamer
from app.answering.validation import (
    INSUFFICIENT_MESSAGE,
    SourceRef,
    ValidatedAnswer,
    validate_answer,
)
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import Citation, Conversation, Message, RetrievalTrace
from app.domain.retrieval import MetadataFilter
from app.llm import prompts
from app.ports.llm import (
    Completed,
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResult,
    Restart,
    TextDelta,
)
from app.retrieval.pipeline import (
    RetrievalConfig,
    RetrievalPipeline,
    RetrievedChunk,
    config_snapshot,
)
from app.retrieval.scope import build_access_scope
from app.services import usage
from app.services.authz import Principal

logger = get_logger(__name__)
HISTORY_CHAR_LIMIT = 2000
_CITATION = re.compile(r"\[S\d+\]")
REFUSAL_MESSAGE = "The assistant could not answer this request."
ERROR_MESSAGE = "The answer could not be generated. Please try again."


@dataclass(frozen=True, slots=True)
class AnswerEvent:
    event: str  # status | sources | token | restart | answer | error | done
    data: Any


def _pages(chunk: RetrievedChunk) -> str:
    start, end = chunk.chunk.page_start, chunk.chunk.page_end
    if start is None:
        return ""
    return str(start) if end in (None, start) else f"{start}-{end}"


def source_payload(ordinal: int, item: RetrievedChunk) -> dict[str, Any]:
    c = item.chunk
    return {
        "ordinal": ordinal,
        "chunk_id": str(c.chunk_id),
        "document_id": str(c.document_id),
        "document_title": c.document_title,
        "page_start": c.page_start,
        "page_end": c.page_end,
        "section_path": list(c.section_path),
        "excerpt": item.excerpt,
        "score": round(item.score, 6),
        "flags": list(c.injection_flags),
    }


async def load_history(
    db: AsyncSession, conversation_id: uuid.UUID, turns: int, before: uuid.UUID
) -> list[LLMMessage]:
    if turns <= 0:
        return []
    rows = list(
        (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conversation_id, Message.id != before)
                .order_by(Message.created_at.desc())
                .limit(turns * 2)
            )
        ).scalars()
    )
    # Citation markers refer to *that* turn's sources; strip them so they cannot be
    # confused with the new turn's [S#] numbering.
    history = [
        LLMMessage(
            "user" if m.role == "user" else "assistant",
            _CITATION.sub("", m.content)[:HISTORY_CHAR_LIMIT],
        )
        for m in reversed(rows)
    ]
    while history and history[0].role != "user":  # must start with a user turn
        history.pop(0)
    # Collapse any consecutive same-role messages (e.g. an unanswered question).
    merged: list[LLMMessage] = []
    for m in history:
        if merged and merged[-1].role == m.role:
            merged[-1] = LLMMessage(m.role, merged[-1].content + "\n\n" + m.content)
        else:
            merged.append(m)
    return merged


def answer_out(
    message: Message, validated: ValidatedAnswer | None, sources: list[dict[str, Any]], cost: float
) -> dict[str, Any]:
    by_sid = {f"S{s['ordinal']}": s for s in sources}
    evidence = []
    if validated is not None:
        for e in validated.evidence:
            s = by_sid[e.source]
            evidence.append(
                {
                    "ordinal": s["ordinal"],
                    "quote": e.quote,
                    "document_id": s["document_id"],
                    "document_title": s["document_title"],
                    "page_start": s["page_start"],
                    "page_end": s["page_end"],
                }
            )
    return {
        "message_id": str(message.id),
        "status": message.answer_status,
        "answer_markdown": message.content,
        "evidence": evidence,
        "explanation": validated.explanation if validated else "",
        "conflicts": [c.__dict__ for c in validated.conflicts] if validated else [],
        "citations": [by_sid[sid] for sid in validated.cited_sources] if validated else [],
        "unsupported_sentences": validated.unsupported_sentences if validated else [],
        "unsupported_citations_removed": validated.unsupported_citations_removed
        if validated
        else 0,
        "usage": {
            "input_tokens": message.input_tokens or 0,
            "output_tokens": message.output_tokens or 0,
            "cost_usd": round(cost, 6),
            "latency_ms": message.latency_ms,
        },
    }


async def answer_question(
    db: AsyncSession,
    principal: Principal,
    conversation: Conversation,
    question: str,
    *,
    settings: Settings,
    pipeline: RetrievalPipeline,
    llm: LLMProvider,
    filters: MetadataFilter,
    config: RetrievalConfig,
) -> AsyncIterator[AnswerEvent]:
    started = time.perf_counter()
    user_message = Message(
        org_id=principal.org_id, conversation_id=conversation.id, role="user", content=question
    )
    db.add(user_message)
    if not conversation.title:
        conversation.title = question.strip()[:120]
    await db.commit()

    history = await load_history(
        db, conversation.id, settings.history_turns, before=user_message.id
    )
    yield AnswerEvent("status", {"stage": "retrieving"})
    scope = await build_access_scope(db, principal, workspace_ids=[conversation.workspace_id])
    retrieval = await pipeline.retrieve(
        db, principal, question, scope=scope, filters=filters, config=config, history=history
    )
    trace = RetrievalTrace(
        org_id=principal.org_id,
        user_id=principal.user_id,
        workspace_id=conversation.workspace_id,
        kind="chat",
        query=question,
        rewritten_queries=retrieval.search_queries,
        config=config_snapshot(config),
        candidates=retrieval.candidates,
        timings_ms=retrieval.timings_ms,
        result_count=len(retrieval.chunks),
    )
    db.add(trace)
    total_cost = 0.0
    for purpose, call in retrieval.llm_calls:
        total_cost += float(
            usage.record(
                db, principal, kind=purpose, result=call, workspace_id=conversation.workspace_id
            )
        )
    await db.flush()

    if not retrieval.sufficient:
        reply = Message(
            org_id=principal.org_id,
            conversation_id=conversation.id,
            role="assistant",
            content=INSUFFICIENT_MESSAGE,
            answer_status="insufficient",
            retrieval_trace_id=trace.id,
            payload={"reason": retrieval.reason},
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
        db.add(reply)
        await db.commit()
        yield AnswerEvent("sources", [])
        yield AnswerEvent(
            "answer", answer_out(reply, None, [], total_cost) | {"reason": retrieval.reason}
        )
        yield AnswerEvent("done", {"message_id": str(reply.id)})
        return

    sources = [source_payload(i + 1, item) for i, item in enumerate(retrieval.chunks)]
    prompt_sources = [
        prompts.PromptSource(
            ordinal=i + 1,
            title=item.chunk.document_title,
            pages=_pages(item),
            section=" > ".join(item.chunk.section_path),
            text=item.excerpt,
        )
        for i, item in enumerate(retrieval.chunks)
    ]
    yield AnswerEvent("sources", sources)
    yield AnswerEvent("status", {"stage": "generating"})

    request = LLMRequest(
        system=prompts.ANSWER_SYSTEM,
        messages=[
            *history,
            LLMMessage("user", prompts.answer_user_message(question, prompt_sources)),
        ],
        purpose="answer",
        max_tokens=settings.llm_max_tokens,
        json_schema=prompts.ANSWER_SCHEMA,
    )
    streamer = JsonFieldStreamer("answer_markdown")
    result: LLMResult | None = None
    try:
        async for event in llm.stream(request):
            if isinstance(event, TextDelta):
                text = streamer.feed(event.text)
                if text:
                    yield AnswerEvent("token", {"text": text})
            elif isinstance(event, Restart):
                streamer = JsonFieldStreamer("answer_markdown")
                yield AnswerEvent("restart", {})
            elif isinstance(event, Completed):
                result = event.result
    except LLMError as exc:
        logger.warning("answer_generation_failed", error=str(exc), retryable=exc.retryable)
        reply = Message(
            org_id=principal.org_id,
            conversation_id=conversation.id,
            role="assistant",
            content=ERROR_MESSAGE,
            answer_status="error",
            retrieval_trace_id=trace.id,
            payload={"error": "llm_unavailable"},
        )
        db.add(reply)
        await db.commit()
        yield AnswerEvent(
            "error",
            {"code": "llm_unavailable", "message": ERROR_MESSAGE, "message_id": str(reply.id)},
        )
        yield AnswerEvent("done", {"message_id": str(reply.id)})
        return

    assert result is not None
    total_cost += float(
        usage.record(
            db, principal, kind="answer", result=result, workspace_id=conversation.workspace_id
        )
    )
    if result.refused:
        validated = None
        status, content = "error", REFUSAL_MESSAGE
        payload: dict[str, Any] = {"refusal_category": result.refusal_category}
    else:
        validated = validate_answer(
            result.text, [SourceRef(f"S{p.ordinal}", p.text) for p in prompt_sources]
        )
        status, content = validated.status, validated.answer_markdown
        payload = {
            "evidence": [e.__dict__ for e in validated.evidence],
            "explanation": validated.explanation,
            "conflicts": [c.__dict__ for c in validated.conflicts],
            "unsupported_sentences": validated.unsupported_sentences,
            "unsupported_citations_removed": validated.unsupported_citations_removed,
            "invalid_quotes_removed": validated.invalid_quotes_removed,
            "parse_error": validated.parse_error,
            "sources": sources,
        }

    reply = Message(
        org_id=principal.org_id,
        conversation_id=conversation.id,
        role="assistant",
        content=content,
        answer_status=status,
        payload=payload,
        retrieval_trace_id=trace.id,
        model=result.model,
        input_tokens=result.usage.input_tokens + result.usage.cache_read_input_tokens,
        output_tokens=result.usage.output_tokens,
        latency_ms=round((time.perf_counter() - started) * 1000),
    )
    db.add(reply)
    await db.flush()
    if validated is not None:
        quotes = {e.source: e.quote for e in validated.evidence}
        by_ordinal = {f"S{i + 1}": item for i, item in enumerate(retrieval.chunks)}
        for sid in validated.cited_sources:
            item = by_ordinal[sid]
            db.add(
                Citation(
                    message_id=reply.id,
                    ordinal=int(sid[1:]),
                    chunk_id=item.chunk.chunk_id,
                    document_id=item.chunk.document_id,
                    document_version=item.chunk.document_version,
                    document_title=item.chunk.document_title,
                    page_start=item.chunk.page_start,
                    page_end=item.chunk.page_end,
                    section_path=list(item.chunk.section_path),
                    quote=quotes.get(sid, item.excerpt[:400]),
                    rerank_score=item.scores.get("rerank"),
                )
            )
    await db.commit()
    yield AnswerEvent("answer", answer_out(reply, validated, sources, total_cost))
    yield AnswerEvent("done", {"message_id": str(reply.id)})
