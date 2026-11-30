from __future__ import annotations

import pytest

from app.db.engine import to_async_dsn


@pytest.mark.parametrize(
    "dsn",
    ["postgresql://u:p@h/db", "postgres://u:p@h/db", "postgresql+asyncpg://u:p@h/db"],
)
def test_to_async_dsn(dsn: str) -> None:
    assert to_async_dsn(dsn) == "postgresql+asyncpg://u:p@h/db"


def test_rejects_non_postgres() -> None:
    with pytest.raises(ValueError):
        to_async_dsn("mysql://u:p@h/db")
