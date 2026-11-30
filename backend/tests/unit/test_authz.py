from __future__ import annotations

from app.db.models import WorkspaceRole
from app.services.authz import WorkspacePermission as P
from app.services.authz import effective_permissions


def test_role_matrix() -> None:
    assert effective_permissions(WorkspaceRole.VIEWER, is_org_admin=False) == {P.READ}
    assert effective_permissions(WorkspaceRole.EDITOR, is_org_admin=False) == {P.READ, P.WRITE}
    assert effective_permissions(WorkspaceRole.ADMIN, is_org_admin=False) == {
        P.READ,
        P.WRITE,
        P.MANAGE,
    }


def test_org_admin_gets_manage_but_not_read() -> None:
    assert effective_permissions(None, is_org_admin=True) == {P.MANAGE}
    assert effective_permissions(WorkspaceRole.VIEWER, is_org_admin=True) == {P.READ, P.MANAGE}


def test_non_member_non_admin_has_nothing() -> None:
    assert effective_permissions(None, is_org_admin=False) == frozenset()
