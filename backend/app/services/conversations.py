"""Conversations (chat history) and semantic search with history."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.db.models import Citation, Conversation, Message, RetrievalTrace
from app.domain.retrieval import MetadataFilter
from app.retrieval.pipeline import (
    RetrievalConfig,
    RetrievalPipeline,
    RetrievalResult,
    config_snapshot,
)
from app.retrieval.scope import build_access_scope
from app.services import usage
from app.services.authz import Principal, WorkspacePermission, authorize_workspace


async def create_conversation(
    db: AsyncSession, principal: Principal, workspace_id: uuid.UUID, title: str | None
) -> Conversation:
    await authorize_workspace(
        db, principal, workspace_id, WorkspacePermission.READ, allow_archived=True
    )
    conversation = Conversation(
        org_id=principal.org_id, workspace_id=workspace_id, user_id=principal.user_id, title=title
    )
    db.add(conversation)
    await db.commit()
    return conversation


async def get_conversation(
    db: AsyncSession, principal: Principal, conversation_id: uuid.UUID
) -> Conversation:
    """Owner only, and only while they can still read the workspace."""
    conversation = await db.get(Conversation, conversation_id)
    if (
        conversation is None
        or conversation.deleted_at is not None
        or conversation.user_id != principal.user_id
        or conversation.org_id != principal.org_id
    ):
        raise NotFoundError("Conversation not found")
    try:
        await authorize_workspace(
            db, principal, conversation.workspace_id, WorkspacePermission.READ, allow_archived=True
        )
    except Exception as exc:
        raise NotFoundError("Conversation not found") from exc
    return conversation


async def list_conversations(
    db: AsyncSession, principal: Principal, *, limit: int
) -> list[Conversation]:
    rows = (
        await db.execute(
            select(Conversation)
            .where(Conversation.user_id == principal.user_id, Conversation.deleted_at.is_(None))
            .order_by(Conversation.updated_at.desc(), Conversation.id)
            .limit(limit)
        )
    ).scalars()
    return list(rows)


async def delete_conversation(
    db: AsyncSession, principal: Principal, conversation_id: uuid.UUID
) -> None:
    conversation = await get_conversation(db, principal, conversation_id)
    conversation.deleted_at = datetime.now(UTC)
    await db.commit()


@dataclass(frozen=True, slots=True)
class MessageView:
    message: Message
    citations: list[Citation]


async def list_messages(
    db: AsyncSession, principal: Principal, conversation_id: uuid.UUID
) -> list[MessageView]:
    await get_conversation(db, principal, conversation_id)
    messages = list(
        (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at, Message.id)
            )
        ).scalars()
    )
    citations: dict[uuid.UUID, list[Citation]] = {}
    if messages:
        for c in (
            await db.execute(
                select(Citation)
                .where(Citation.message_id.in_([m.id for m in messages]))
                .order_by(Citation.ordinal)
            )
        ).scalars():
            citations.setdefault(c.message_id, []).append(c)
    return [MessageView(m, citations.get(m.id, [])) for m in messages]


async def set_feedback(
    db: AsyncSession, principal: Principal, message_id: uuid.UUID, value: int, comment: str | None
) -> None:
    message = await db.get(Message, message_id)
    if message is None or message.role != "assistant":
        raise NotFoundError("Message not found")
    await get_conversation(db, principal, message.conversation_id)
    message.feedback, message.feedback_comment = value, comment
    await db.commit()


# --- Search -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    result: RetrievalResult
    trace_id: uuid.UUID


async def search(
    db: AsyncSession,
    principal: Principal,
    query: str,
    *,
    workspace_ids: list[uuid.UUID] | None,
    filters: MetadataFilter,
    config: RetrievalConfig,
    pipeline: RetrievalPipeline,
) -> SearchOutcome:
    scope = await build_access_scope(db, principal, workspace_ids=workspace_ids)
    result = await pipeline.retrieve(
        db, principal, query, scope=scope, filters=filters, config=config
    )
    trace = RetrievalTrace(
        org_id=principal.org_id,
        user_id=principal.user_id,
        workspace_id=workspace_ids[0] if workspace_ids and len(workspace_ids) == 1 else None,
        kind="search",
        query=result.query,
        rewritten_queries=result.search_queries,
        config=config_snapshot(config),
        candidates=result.candidates,
        timings_ms=result.timings_ms,
        result_count=len(result.chunks),
    )
    db.add(trace)
    for purpose, call in result.llm_calls:
        usage.record(db, principal, kind=purpose, result=call, workspace_id=trace.workspace_id)
    await db.commit()
    return SearchOutcome(result, trace.id)


async def search_history(
    db: AsyncSession, principal: Principal, *, limit: int
) -> list[RetrievalTrace]:
    rows = (
        await db.execute(
            select(RetrievalTrace)
            .where(RetrievalTrace.user_id == principal.user_id, RetrievalTrace.kind == "search")
            .order_by(RetrievalTrace.created_at.desc())
            .limit(limit)
        )
    ).scalars()
    return list(rows)
