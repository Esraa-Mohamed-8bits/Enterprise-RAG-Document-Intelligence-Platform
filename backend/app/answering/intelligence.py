"""Document summarisation (map-reduce) and structured extraction, with citations.

Both read only the current indexed version of a document the caller can READ, pass
its chunks as untrusted ``<source>`` blocks, and validate every citation against the
chunks actually supplied.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answering.validation import clean_citations, sanitize_markdown
from app.core.errors import InvalidInputError, ServiceUnavailableError
from app.db.models import ChunkRecord, Document
from app.llm import prompts
from app.ports.embeddings import TokenCounter
from app.ports.llm import LLMError, LLMMessage, LLMProvider, LLMRequest, LLMResult
from app.services import usage
from app.services.authz import Principal
from app.services.documents import DocumentAction, authorize_document

MAP_GROUP_TOKENS = 12_000
MAX_MAP_CALLS = 20
EXTRACT_TOKENS = 30_000
MAX_SCHEMA_PROPERTIES = 50
MAX_SCHEMA_DEPTH = 4
STYLES = {
    "brief": "Write 3-5 sentences.",
    "detailed": "Write a structured summary with short sections.",
    "bullets": "Write 5-10 bullet points.",
}


@dataclass
class ChunkSource:
    ordinal: int
    chunk: ChunkRecord

    def prompt_source(self, title: str) -> prompts.PromptSource:
        c = self.chunk
        pages = (
            ""
            if c.page_start is None
            else (
                str(c.page_start)
                if c.page_end in (None, c.page_start)
                else f"{c.page_start}-{c.page_end}"
            )
        )
        return prompts.PromptSource(self.ordinal, title, pages, " > ".join(c.section_path), c.text)

    def citation(self) -> dict[str, Any]:
        c = self.chunk
        return {
            "ordinal": self.ordinal,
            "chunk_id": str(c.id),
            "chunk_index": c.chunk_index,
            "page_start": c.page_start,
            "page_end": c.page_end,
            "section_path": list(c.section_path),
        }


async def _load(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> tuple[Document, list[ChunkSource]]:
    access = await authorize_document(db, principal, document_id, DocumentAction.READ)
    doc = access.document
    if doc.current_version == 0:
        raise InvalidInputError("The document has not been indexed yet")
    rows = (
        await db.execute(
            select(ChunkRecord)
            .where(
                ChunkRecord.document_id == doc.id,
                ChunkRecord.document_version == doc.current_version,
            )
            .order_by(ChunkRecord.chunk_index)
        )
    ).scalars()
    return doc, [ChunkSource(i + 1, c) for i, c in enumerate(rows)]


async def _call(llm: LLMProvider, request: LLMRequest) -> LLMResult:
    try:
        result = await llm.complete(request)
    except LLMError as exc:
        raise ServiceUnavailableError("The language model is unavailable; please retry") from exc
    if result.refused:
        raise InvalidInputError("The request was declined by the model")
    return result


def _groups(
    sources: list[ChunkSource], counter: TokenCounter, budget: int
) -> list[list[ChunkSource]]:
    groups: list[list[ChunkSource]] = [[]]
    used = 0
    for s in sources:
        tokens = s.chunk.token_count or counter.count(s.chunk.text)
        if groups[-1] and used + tokens > budget:
            groups.append([])
            used = 0
        groups[-1].append(s)
        used += tokens
    return groups


async def summarize(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    style: str,
    llm: LLMProvider,
    counter: TokenCounter,
) -> dict[str, Any]:
    doc, sources = await _load(db, principal, document_id)
    groups = _groups(sources, counter, MAP_GROUP_TOKENS)
    truncated = len(groups) > MAX_MAP_CALLS
    groups = groups[:MAX_MAP_CALLS]
    instruction = STYLES.get(style, STYLES["brief"])
    calls: list[LLMResult] = []

    partials: list[str] = []
    for group in groups:
        result = await _call(
            llm,
            LLMRequest(
                system=prompts.SUMMARIZE_SYSTEM,
                messages=[
                    LLMMessage(
                        "user",
                        prompts.render_sources([s.prompt_source(doc.title) for s in group])
                        + f"\n\nTask: {instruction}",
                    )
                ],
                purpose="summarize_map",
                json_schema=prompts.SUMMARY_SCHEMA,
            ),
        )
        calls.append(result)
        partials.append(_summary_text(result.text))

    final = partials[0] if partials else ""
    if len(partials) > 1:
        # Reduce: partial summaries keep the global [S#] numbering of the chunks they cite.
        combined = "\n\n".join(f"Part {i + 1}:\n{p}" for i, p in enumerate(partials))
        result = await _call(
            llm,
            LLMRequest(
                system=prompts.SUMMARIZE_SYSTEM
                + " The sources are partial summaries; keep their [S#] citations exactly.",
                messages=[
                    LLMMessage(
                        "user",
                        f"<sources>\n{prompts.neutralise(combined)}\n</sources>"
                        f"\n\nTask: {instruction}",
                    )
                ],
                purpose="summarize_reduce",
                json_schema=prompts.SUMMARY_SCHEMA,
            ),
        )
        calls.append(result)
        final = _summary_text(result.text)

    valid = {f"S{s.ordinal}" for s in sources}
    summary, cited, removed = clean_citations(sanitize_markdown(final), valid)
    by_sid = {f"S{s.ordinal}": s for s in sources}
    for call in calls:
        usage.record(db, principal, kind="summarize", result=call, workspace_id=doc.workspace_id)
    await db.commit()
    return {
        "document_id": str(doc.id),
        "version": doc.current_version,
        "summary_markdown": summary,
        "citations": [by_sid[sid].citation() for sid in cited],
        "unsupported_citations_removed": removed,
        "truncated": truncated,
        "llm_calls": len(calls),
    }


def _summary_text(raw: str) -> str:
    try:
        return str(json.loads(raw).get("summary", ""))
    except (ValueError, AttributeError):
        return ""


# --- Extraction -----------------------------------------------------------------------------


def strict_schema(schema: Any, depth: int = 0, counter: list[int] | None = None) -> dict[str, Any]:
    """Normalise a user JSON schema for structured outputs: objects closed with all
    properties required, every value nullable (null = not found), size bounded."""
    counter = counter if counter is not None else [0]
    if not isinstance(schema, dict) or depth > MAX_SCHEMA_DEPTH:
        raise InvalidInputError("Unsupported or too deeply nested schema")
    kind = schema.get("type")
    description = (
        {"description": str(schema["description"])[:500]} if "description" in schema else {}
    )
    if kind == "object":
        properties = schema.get("properties")
        if not isinstance(properties, dict) or not properties:
            raise InvalidInputError("Object schemas need at least one property")
        counter[0] += len(properties)
        if counter[0] > MAX_SCHEMA_PROPERTIES:
            raise InvalidInputError(f"At most {MAX_SCHEMA_PROPERTIES} properties are supported")
        props = {str(k)[:64]: strict_schema(v, depth + 1, counter) for k, v in properties.items()}
        return {
            "type": ["object", "null"],
            "properties": props,
            "required": list(props),
            "additionalProperties": False,
            **description,
        }
    if kind == "array":
        return {
            "type": ["array", "null"],
            "items": _not_null(
                strict_schema(schema.get("items", {"type": "string"}), depth + 1, counter)
            ),
            **description,
        }
    if kind in ("string", "number", "integer", "boolean"):
        out: dict[str, Any] = {"type": [kind, "null"], **description}
        if kind == "string" and isinstance(schema.get("enum"), list):
            out = {
                "type": ["string", "null"],
                "enum": [*[str(v) for v in schema["enum"]][:100], None],
                **description,
            }
        return out
    raise InvalidInputError(f"Unsupported schema type: {kind!r}")


def _not_null(schema: dict[str, Any]) -> dict[str, Any]:
    kinds = schema.get("type")
    if isinstance(kinds, list):
        schema = {**schema, "type": next(k for k in kinds if k != "null")}
        if "enum" in schema:
            schema["enum"] = [v for v in schema["enum"] if v is not None]
    return schema


async def extract(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    schema: dict[str, Any],
    instructions: str | None,
    llm: LLMProvider,
    counter: TokenCounter,
) -> dict[str, Any]:
    if schema.get("type") != "object":
        raise InvalidInputError("The extraction schema must be an object")
    data_schema = _not_null(strict_schema(schema))
    wrapper = {
        "type": "object",
        "properties": {
            "data": data_schema,
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"field": {"type": "string"}, "source": {"type": "string"}},
                    "required": ["field", "source"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["data", "citations"],
        "additionalProperties": False,
    }
    doc, sources = await _load(db, principal, document_id)
    group = _groups(sources, counter, EXTRACT_TOKENS)
    used = group[0] if group else []
    task = f"\n\nInstructions: {prompts.neutralise(instructions[:2000])}" if instructions else ""
    result = await _call(
        llm,
        LLMRequest(
            system=prompts.EXTRACT_SYSTEM,
            messages=[
                LLMMessage(
                    "user",
                    prompts.render_sources([s.prompt_source(doc.title) for s in used]) + task,
                )
            ],
            purpose="extract",
            json_schema=wrapper,
        ),
    )
    usage.record(db, principal, kind="extract", result=result, workspace_id=doc.workspace_id)
    await db.commit()
    try:
        parsed = json.loads(result.text)
        data, raw_citations = parsed["data"], parsed.get("citations") or []
    except (ValueError, KeyError, TypeError) as exc:
        raise ServiceUnavailableError(
            "The model returned an invalid extraction; please retry"
        ) from exc
    by_sid = {f"S{s.ordinal}": s for s in used}
    citations = [
        {"field": str(c.get("field", ""))[:200], **by_sid[str(c.get("source"))].citation()}
        for c in raw_citations
        if isinstance(c, dict) and str(c.get("source")) in by_sid
    ]
    return {
        "document_id": str(doc.id),
        "version": doc.current_version,
        "data": data,
        "citations": citations,
        "invalid_citations_removed": len(raw_citations) - len(citations),
        "truncated": len(used) < len(sources),
    }
