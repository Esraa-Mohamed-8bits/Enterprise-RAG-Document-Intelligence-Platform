from __future__ import annotations

import pytest

from app.cli import main
from tests.api.conftest import DbHelper


def test_bootstrap_creates_org_and_owner(db: DbHelper, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXA_DATABASE_URL", db.url)
    monkeypatch.setenv("NEXA_BOOTSTRAP_PASSWORD", "a-strong-bootstrap-passphrase")
    args = [
        "bootstrap",
        "--org-name",
        "Acme",
        "--org-slug",
        "acme",
        "--email",
        "Owner@Acme.example.com",
        "--full-name",
        "Ada",
    ]
    assert main(args) == 0
    rows = db.sql(
        "SELECT u.org_role, u.email, o.slug FROM users u JOIN organizations o ON o.id = u.org_id"
    )
    assert [(r["org_role"], r["email"], r["slug"]) for r in rows] == [
        ("owner", "Owner@acme.example.com", "acme")
    ]
    assert db.sql("SELECT action FROM audit_log")[0]["action"] == "org.bootstrap"
    assert main(args) == 1  # duplicate slug/email


def test_bootstrap_rejects_weak_password(db: DbHelper, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXA_DATABASE_URL", db.url)
    monkeypatch.setenv("NEXA_BOOTSTRAP_PASSWORD", "short")
    with pytest.raises(SystemExit):
        main(
            [
                "bootstrap",
                "--org-name",
                "A",
                "--org-slug",
                "a",
                "--email",
                "o@a.example.com",
                "--full-name",
                "O",
            ]
        )
    assert db.sql("SELECT count(*) AS n FROM organizations")[0]["n"] == 0
