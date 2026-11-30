from __future__ import annotations

import uuid

import pytest

from app.domain.retrieval import AccessScope

ORG = uuid.uuid4()
OTHER_ORG = uuid.uuid4()
WS = uuid.uuid4()
OTHER_WS = uuid.uuid4()
DOC = uuid.uuid4()


def _scope(**kw: object) -> AccessScope:
    base: dict[str, object] = {
        "org_id": ORG,
        "user_id": uuid.uuid4(),
        "workspace_ids": frozenset({WS}),
    }
    base.update(kw)
    return AccessScope(**base)  # type: ignore[arg-type]


def test_empty_scope_fails_closed() -> None:
    with pytest.raises(ValueError, match="fail closed"):
        _scope(workspace_ids=frozenset())


def test_allows_workspace_document() -> None:
    assert _scope().allows(org_id=ORG, workspace_id=WS, document_id=DOC, restricted=False)


@pytest.mark.parametrize(
    ("org", "ws"),
    [(OTHER_ORG, WS), (ORG, OTHER_WS), (OTHER_ORG, OTHER_WS)],
)
def test_denies_cross_tenant(org: uuid.UUID, ws: uuid.UUID) -> None:
    assert not _scope().allows(org_id=org, workspace_id=ws, document_id=DOC, restricted=False)


def test_restricted_documents_need_explicit_grant() -> None:
    assert not _scope().allows(org_id=ORG, workspace_id=WS, document_id=DOC, restricted=True)
    granted = _scope(restricted_document_ids=frozenset({DOC}))
    assert granted.allows(org_id=ORG, workspace_id=WS, document_id=DOC, restricted=True)


def test_grant_does_not_cross_workspaces() -> None:
    granted = _scope(restricted_document_ids=frozenset({DOC}))
    assert not granted.allows(org_id=ORG, workspace_id=OTHER_WS, document_id=DOC, restricted=True)
