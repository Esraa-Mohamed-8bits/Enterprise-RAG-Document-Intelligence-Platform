from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import NotFoundError, PermissionDeniedError
from app.core.request_context import new_request_id
from app.main import create_app


class Payload(BaseModel):
    password: str
    count: int


def _app_with_routes(settings: Settings) -> FastAPI:
    app = create_app(settings, dependency_checks=[])

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("database password is hunter2")

    @app.get("/missing")
    async def missing() -> None:
        raise NotFoundError("Document not found", details={"document_id": "abc"})

    @app.get("/forbidden")
    async def forbidden() -> None:
        raise PermissionDeniedError("No access to workspace")

    @app.post("/validate")
    async def validate(payload: Payload) -> dict[str, int]:
        return {"count": payload.count}

    return app


def test_app_error_envelope(settings: Settings) -> None:
    with TestClient(_app_with_routes(settings)) as client:
        response = client.get("/missing")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["details"] == {"document_id": "abc"}
    assert error["request_id"] == response.headers["x-request-id"]


def test_forbidden(settings: Settings) -> None:
    with TestClient(_app_with_routes(settings)) as client:
        assert client.get("/forbidden").json()["error"]["code"] == "forbidden"


def test_unhandled_errors_are_generic(settings: Settings) -> None:
    with TestClient(_app_with_routes(settings), raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in response.text


def test_validation_errors_do_not_echo_input(settings: Settings) -> None:
    with TestClient(_app_with_routes(settings)) as client:
        response = client.post("/validate", json={"password": "s3cr3t-value", "count": "nope"})
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    assert body["details"]["errors"][0]["loc"] == ["body", "count"]
    assert "s3cr3t-value" not in response.text and "nope" not in response.text


def test_unknown_route_uses_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_request_id_propagation(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"X-Request-ID": "trace-12345678"})
    assert response.headers["x-request-id"] == "trace-12345678"


def test_unsafe_request_id_is_replaced(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"X-Request-ID": "bad id\r\ninjected"})
    assert response.headers["x-request-id"] != "bad id\r\ninjected"
    assert len(response.headers["x-request-id"]) == 32


def test_new_request_id() -> None:
    assert new_request_id("abc") != "abc"  # too short
    assert new_request_id("abcd-1234_ok") == "abcd-1234_ok"


def test_security_headers(client: TestClient) -> None:
    headers = client.get("/api/v1/health/live").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["content-security-policy"].startswith("default-src 'none'")
    assert "strict-transport-security" not in headers  # only when deployed


def test_docs_can_be_disabled(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"enable_docs": False}), dependency_checks=[])
    with TestClient(app) as client:
        assert client.get("/api/v1/openapi.json").status_code == 404


def test_cors_only_for_configured_origins(settings: Settings) -> None:
    app = create_app(
        settings.model_copy(update={"cors_origins": ["https://app.example.test"]}),
        dependency_checks=[],
    )
    with TestClient(app) as client:
        allowed = client.get("/api/v1/health/live", headers={"Origin": "https://app.example.test"})
        denied = client.get("/api/v1/health/live", headers={"Origin": "https://evil.test"})
    assert allowed.headers["access-control-allow-origin"] == "https://app.example.test"
    assert "access-control-allow-origin" not in denied.headers
