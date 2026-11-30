from __future__ import annotations

import json

import pytest

from app.core.logging import REDACTED, configure_logging, get_logger


def test_secret_keys_are_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", json_logs=True)
    get_logger("t").info("login_attempt", user="alice", password="hunter2", api_key="sk-123")
    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "login_attempt"
    assert record["user"] == "alice"
    assert record["password"] == REDACTED
    assert record["api_key"] == REDACTED
    assert "hunter2" not in line
