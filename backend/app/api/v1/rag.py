"""Search, conversations (grounded Q&A with streaming) and document intelligence."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from app.answering import intelligence
from app.answering.service import answer_question
from app.api.deps import (
    CurrentUser,
    DbDep,
    LimiterDep,
    SettingsDep,
    apply_rate_limit_headers,
    raise_if_limited,
)
from app.ports.embeddings import TokenCounter
from app.ports.llm import LLMProvider
from app.retrieval.pipeline import RetrievalConfig, RetrievalPipeline
from app.schemas.rag import (
    CitationOut,
    CompareIn,
    ConversationCreate,
    ConversationOut,
    ExtractIn,
    FeedbackIn,
    MessageCreate,
    MessageOut,
    QuestionsIn,
    SearchHistoryItem,
    SearchHit,
    SearchRequest,
    SearchResponse,
    SummarizeIn,
)
from app.services import conversations as conv_service
from app.services import usage
from app.services.authz import Principal

router = APIRouter(tags=["search & answers"])


def _pipeline(request: Request) -> RetrievalPipeline:
    pipeline: RetrievalPipeline = request.app.state.retrieval_pipeline
    return pipeline


def _llm(request: Request) -> LLMProvider:
    llm: LLMProvider = request.app.state.llm
    return llm


def _counter(request: Request) -> TokenCounter:
    counter: TokenCounter = request.app.state.token_counter
    return counter


def _limit(bucket: str, attr: str) -> Any:
    async def dependency(
        principal: CurrentUser, limiter: LimiterDep, settings: SettingsDep, response: Response
    ) -> Principal:
        result = await limiter.hit(bucket, str(principal.user_id), getattr(settings, attr), 60)
        raise_if_limited(result)
        apply_rate_limit_headers(response, result)
        return principal

    return Depends(dependency)


SearchUser = Annotated[Principal, _limit("search", "search_rate_limit_per_minute")]
ChatUser = Annotated[Principal, _limit("chat", "chat_rate_limit_per_minute")]


# --- Search ----------------------------------------------------------------------------


@router.post("/search", response_model=SearchResponse, summary="Semantic / keyword / hybrid search")
async def search(
    body: SearchRequest, request: Request, principal: SearchUser, db: DbDep, settings: SettingsDep
) -> SearchResponse:
    config = RetrievalConfig.from_settings(
        settings, **body.options.overrides(), retry_with_rewrite=False, condense_followups=False
    )
    if config.multi_query:
        await usage.check_budget(db, principal)
    outcome = await conv_service.search(
        db,
        principal,
        body.query,
        workspace_ids=body.workspace_ids,
        filters=body.filters.to_domain(),
        config=config,
        pipeline=_pipeline(request),
    )
    r = outcome.result
    return SearchResponse(
        trace_id=outcome.trace_id,
        query=r.query,
        search_queries=r.search_queries,
        results=[
            SearchHit(
                chunk_id=c.chunk.chunk_id,
                document_id=c.chunk.document_id,
                document_title=c.chunk.document_title,
                workspace_id=c.chunk.workspace_id,
                page_start=c.chunk.page_start,
                page_end=c.chunk.page_end,
                section_path=list(c.chunk.section_path),
                excerpt=c.excerpt,
                score=c.score,
                scores=c.scores,
                flags=list(c.chunk.injection_flags),
            )
            for c in r.chunks
        ],
        sufficient=r.sufficient,
        reason=r.reason,
        timings_ms=r.timings_ms,
    )


@router.get("/search/history", response_model=list[SearchHistoryItem])
async def search_history(
    principal: CurrentUser, db: DbDep, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[SearchHistoryItem]:
    traces = await conv_service.search_history(db, principal, limit=limit)
    return [
        SearchHistoryItem(
            trace_id=t.id, query=t.query, result_count=t.result_count, created_at=t.created_at
        )
        for t in traces
    ]


# --- Conversations ---------------------------------------------------------------------------


def _conversation_out(c: Any) -> ConversationOut:
    return ConversationOut(
        id=c.id,
        workspace_id=c.workspace_id,
        title=c.title,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.post("/conversations", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: ConversationCreate, principal: CurrentUser, db: DbDep
) -> ConversationOut:
    return _conversation_out(
        await conv_service.create_conversation(db, principal, body.workspace_id, body.title)
    )


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(
    principal: CurrentUser, db: DbDep, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[ConversationOut]:
    return [
        _conversation_out(c)
        for c in await conv_service.list_conversations(db, principal, limit=limit)
    ]


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
async def get_conversation(
    conversation_id: uuid.UUID, principal: CurrentUser, db: DbDep
) -> ConversationOut:
    return _conversation_out(await conv_service.get_conversation(db, principal, conversation_id))


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, principal: CurrentUser, db: DbDep
) -> Response:
    await conv_service.delete_conversation(db, principal, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: uuid.UUID, principal: CurrentUser, db: DbDep
) -> list[MessageOut]:
    views = await conv_service.list_messages(db, principal, conversation_id)
    return [
        MessageOut(
            id=v.message.id,
            role="user" if v.message.role == "user" else "assistant",
            content=v.message.content,
            answer_status=v.message.answer_status,
            details=v.message.payload,
            feedback=v.message.feedback,
            created_at=v.message.created_at,
            citations=[
                CitationOut(
                    ordinal=c.ordinal,
                    chunk_id=c.chunk_id,
                    document_id=c.document_id,
                    document_title=c.document_title,
                    document_version=c.document_version,
                    page_start=c.page_start,
                    page_end=c.page_end,
                    section_path=list(c.section_path),
                    quote=c.quote,
                )
                for c in v.citations
            ],
        )
        for v in views
    ]


@router.post(
    "/conversations/{conversation_id}/messages",
    summary="Ask a question (SSE stream with Accept: text/event-stream, otherwise JSON)",
)
async def ask(
    conversation_id: uuid.UUID,
    body: MessageCreate,
    request: Request,
    principal: ChatUser,
    db: DbDep,
    settings: SettingsDep,
) -> Response:
    conversation = await conv_service.get_conversation(db, principal, conversation_id)
    await usage.check_budget(db, principal)
    config = RetrievalConfig.from_settings(settings, **body.options.overrides())
    filters = body.filters.to_domain()
    pipeline, llm = _pipeline(request), _llm(request)
    factory = request.app.state.session_factory

    async def events() -> AsyncIterator[tuple[str, Any]]:
        # A dedicated session: the request-scoped one may close before the stream ends.
        async with factory() as session:
            conv = await session.get(type(conversation), conversation.id)
            async for event in answer_question(
                session,
                principal,
                conv,
                body.content,
                settings=settings,
                pipeline=pipeline,
                llm=llm,
                filters=filters,
                config=config,
            ):
                yield event.event, event.data

    if "text/event-stream" in request.headers.get("accept", ""):

        async def sse() -> AsyncIterator[str]:
            async for name, data in events():
                yield f"event: {name}\ndata: {json.dumps(data, default=str)}\n\n"

        return StreamingResponse(
            sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    final: dict[str, Any] = {}
    async for name, data in events():
        if name in ("answer", "error"):
            final = {"event": name, **data}
    status_code = (
        status.HTTP_200_OK
        if final.get("event") == "answer"
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return Response(
        json.dumps(final, default=str), status_code=status_code, media_type="application/json"
    )


@router.post("/messages/{message_id}/feedback", status_code=status.HTTP_204_NO_CONTENT)
async def feedback(
    message_id: uuid.UUID, body: FeedbackIn, principal: CurrentUser, db: DbDep
) -> Response:
    await conv_service.set_feedback(db, principal, message_id, body.value, body.comment)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Document intelligence ------------------------------------------------------------------


@router.post("/documents/compare", summary="Compare two documents with citations to both")
async def compare_documents(
    body: CompareIn, request: Request, principal: ChatUser, db: DbDep
) -> dict[str, Any]:
    await usage.check_budget(db, principal)
    return await intelligence.compare(
        db,
        principal,
        (body.document_ids[0], body.document_ids[1]),
        aspects=body.aspects,
        llm=_llm(request),
        embedder=_pipeline(request).embedder,
        counter=_counter(request),
    )


@router.post(
    "/documents/{document_id}/questions",
    summary="Generate review candidates: questions with verbatim evidence",
)
async def generate_questions(
    document_id: uuid.UUID, body: QuestionsIn, request: Request, principal: ChatUser, db: DbDep
) -> dict[str, Any]:
    await usage.check_budget(db, principal)
    return await intelligence.generate_questions(
        db, principal, document_id, count=body.count, llm=_llm(request), counter=_counter(request)
    )


@router.post("/documents/{document_id}/summarize", summary="Summarise a document with citations")
async def summarize(
    document_id: uuid.UUID, body: SummarizeIn, request: Request, principal: ChatUser, db: DbDep
) -> dict[str, Any]:
    await usage.check_budget(db, principal)
    return await intelligence.summarize(
        db, principal, document_id, style=body.style, llm=_llm(request), counter=_counter(request)
    )


@router.post(
    "/documents/{document_id}/extract",
    summary="Extract structured fields (JSON Schema) with citations",
)
async def extract(
    document_id: uuid.UUID, body: ExtractIn, request: Request, principal: ChatUser, db: DbDep
) -> dict[str, Any]:
    await usage.check_budget(db, principal)
    return await intelligence.extract(
        db,
        principal,
        document_id,
        schema=body.schema_,
        instructions=body.instructions,
        llm=_llm(request),
        counter=_counter(request),
    )
