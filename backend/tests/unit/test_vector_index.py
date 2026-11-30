"""VectorIndex contract tests, run against the in-memory fake and (if configured) real Qdrant.

Set NEXA_TEST_QDRANT_URL (and NEXA_TEST_QDRANT_API_KEY) to include Qdrant.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import pytest

from app.adapters.fakes import HashEmbedding, InMemoryVectorIndex, TermFrequencySparse
from app.adapters.qdrant_index import QdrantVectorIndex, build_filter, collection_name
from app.domain.retrieval import AccessScope, Chunk, MetadataFilter
from app.ports.vector_index import VectorIndex

EMB = HashEmbedding(dimension=32)
SPARSE = TermFrequencySparse()
ORG_A, ORG_B = uuid.uuid4(), uuid.uuid4()
WS_A1, WS_A2, WS_B = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _chunk(
    org: uuid.UUID,
    ws: uuid.UUID,
    text: str,
    *,
    restricted: bool = False,
    version: int = 1,
    doc: uuid.UUID | None = None,
    index: int = 0,
    tags: tuple[str, ...] = (),
) -> Chunk:
    document = doc or uuid.uuid4()
    return Chunk(
        chunk_id=uuid.uuid5(uuid.NAMESPACE_OID, f"{document}:{version}:{index}"),
        document_id=document,
        document_version=version,
        org_id=org,
        workspace_id=ws,
        restricted=restricted,
        chunk_index=index,
        text=text,
        page_start=1,
        page_end=1,
        mime_type="application/pdf",
        tags=tags,
    )


async def _add(index: VectorIndex, chunks: list[Chunk]) -> None:
    texts = [c.text for c in chunks]
    await index.upsert(chunks, EMB.embed_documents(texts), SPARSE.encode_documents(texts))


def _scope(
    org: uuid.UUID, *workspaces: uuid.UUID, granted: frozenset[uuid.UUID] = frozenset()
) -> AccessScope:
    return AccessScope(
        org_id=org,
        user_id=uuid.uuid4(),
        workspace_ids=frozenset(workspaces),
        restricted_document_ids=granted,
    )


@pytest.fixture(params=["memory", "qdrant"])
async def index(request: pytest.FixtureRequest) -> AsyncIterator[VectorIndex]:
    if request.param == "memory":
        yield InMemoryVectorIndex()
        return
    url = os.getenv("NEXA_TEST_QDRANT_URL")
    if not url:
        pytest.skip("NEXA_TEST_QDRANT_URL not set")
    from qdrant_client import AsyncQdrantClient

    client = AsyncQdrantClient(url=url, api_key=os.getenv("NEXA_TEST_QDRANT_API_KEY"))
    name = collection_name("test", f"hash-{uuid.uuid4().hex[:8]}")
    qdrant = QdrantVectorIndex(client, collection=name, dense_dimension=EMB.dimension)
    await qdrant.ensure_ready()
    await qdrant.ensure_ready()  # idempotent
    try:
        yield qdrant
    finally:
        await client.delete_collection(name)
        await client.close()


async def _ids(
    index: VectorIndex, query: str, scope: AccessScope, filters: MetadataFilter | None = None
) -> set[uuid.UUID]:
    filters = filters or MetadataFilter()
    dense = await index.search_dense(EMB.embed_query(query), scope, filters, 50)
    sparse = await index.search_sparse(SPARSE.encode_query(query), scope, filters, 50)
    return {r.chunk.chunk_id for r in dense} | {r.chunk.chunk_id for r in sparse}


async def test_tenant_and_workspace_isolation(index: VectorIndex) -> None:
    # Identical text everywhere: only the scope can tell them apart.
    a1 = _chunk(ORG_A, WS_A1, "termination notice period ninety days")
    a2 = _chunk(ORG_A, WS_A2, "termination notice period ninety days")
    b = _chunk(ORG_B, WS_B, "termination notice period ninety days")
    await _add(index, [a1, a2, b])

    assert await _ids(index, "termination notice", _scope(ORG_A, WS_A1)) == {a1.chunk_id}
    assert await _ids(index, "termination notice", _scope(ORG_A, WS_A1, WS_A2)) == {
        a1.chunk_id,
        a2.chunk_id,
    }
    assert await _ids(index, "termination notice", _scope(ORG_B, WS_B)) == {b.chunk_id}
    # A forged scope that names another org's workspace still cannot cross orgs.
    assert await _ids(index, "termination notice", _scope(ORG_A, WS_B)) == set()


async def test_restricted_documents_need_a_grant(index: VectorIndex) -> None:
    public = _chunk(ORG_A, WS_A1, "salary bands for engineers")
    secret = _chunk(ORG_A, WS_A1, "salary bands for executives", restricted=True)
    await _add(index, [public, secret])
    assert await _ids(index, "salary bands", _scope(ORG_A, WS_A1)) == {public.chunk_id}
    granted = _scope(ORG_A, WS_A1, granted=frozenset({secret.document_id}))
    assert await _ids(index, "salary bands", granted) == {public.chunk_id, secret.chunk_id}


async def test_metadata_filters_only_narrow(index: VectorIndex) -> None:
    tagged = _chunk(ORG_A, WS_A1, "invoice payment terms", tags=("finance",))
    other = _chunk(ORG_A, WS_A1, "invoice payment terms", tags=("legal",))
    foreign = _chunk(ORG_B, WS_B, "invoice payment terms", tags=("finance",))
    await _add(index, [tagged, other, foreign])
    scope = _scope(ORG_A, WS_A1)
    assert await _ids(index, "invoice", scope, MetadataFilter(tags=frozenset({"finance"}))) == {
        tagged.chunk_id
    }
    # Filtering by another org's document id cannot widen the scope.
    leak = MetadataFilter(document_ids=frozenset({foreign.document_id}))
    assert await _ids(index, "invoice", scope, leak) == set()


async def test_payload_update_delete_and_count(index: VectorIndex) -> None:
    doc = uuid.uuid4()
    v1 = [
        _chunk(ORG_A, WS_A1, f"policy text part {i}", doc=doc, index=i, version=1) for i in range(3)
    ]
    v2 = [
        _chunk(ORG_A, WS_A1, f"policy text part {i}", doc=doc, index=i, version=2) for i in range(2)
    ]
    await _add(index, v1 + v2)
    await _add(index, v2)  # idempotent: same ids
    assert await index.count_document(ORG_A, doc) == 5

    await index.update_document_payload(ORG_A, doc, {"restricted": True})
    assert await _ids(index, "policy text", _scope(ORG_A, WS_A1)) == set()
    await index.update_document_payload(ORG_A, doc, {"restricted": False, "tags": ("hr",)})
    hr = MetadataFilter(tags=frozenset({"hr"}))
    assert len(await _ids(index, "policy text", _scope(ORG_A, WS_A1), hr)) == 5

    await index.delete_document(ORG_A, doc, version=2)
    assert await index.count_document(ORG_A, doc) == 3
    await index.delete_document(ORG_A, doc, below_version=2)
    assert await index.count_document(ORG_A, doc) == 0
    await index.delete_document(ORG_B, doc)  # other org: no-op, no error


async def test_scored_results_carry_provenance(index: VectorIndex) -> None:
    c = _chunk(ORG_A, WS_A1, "data retention period is seven years")
    await _add(index, [c])
    [hit] = await index.search_sparse(
        SPARSE.encode_query("retention period"), _scope(ORG_A, WS_A1), MetadataFilter(), 5
    )
    assert hit.chunk.chunk_id == c.chunk_id and hit.chunk.document_id == c.document_id
    assert hit.rank == 1 and hit.score > 0
    assert hit.chunk.text == ""  # text is hydrated from PostgreSQL, never stored in the index


def test_build_filter_structure() -> None:
    granted = uuid.uuid4()
    f = build_filter(
        _scope(ORG_A, WS_A1, granted=frozenset({granted})), MetadataFilter(tags=frozenset({"x"}))
    )
    assert f.must is not None
    keys = [getattr(c, "key", None) for c in f.must]
    assert keys[:2] == ["org_id", "workspace_id"] and keys[-1] == "tags"
    assert isinstance(f.must, list)
    visibility = f.must[2]
    assert [c.key for c in visibility.should] == ["restricted", "document_id"]  # type: ignore[union-attr]


def test_collection_name_per_model() -> None:
    assert collection_name("chunks", "BAAI/bge-small-en-v1.5") == "chunks__baai_bge_small_en_v1_5"
