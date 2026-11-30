from __future__ import annotations

from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from app.adapters.storage import LocalFileStorage, S3Storage, content_disposition


@pytest.fixture(autouse=True)
def _fake_aws_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee these tests can never reach a real AWS account."""
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SECURITY_TOKEN",
    ):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture
def source(tmp_path: Path) -> str:
    path = tmp_path / "upload.bin"
    path.write_bytes(b"%PDF-1.4 test")
    return str(path)


async def test_local_roundtrip_and_prefix_delete(tmp_path: Path, source: str) -> None:
    storage = LocalFileStorage(str(tmp_path / "store"))
    stored = await storage.put_file("org/doc/original", source, "application/pdf")
    assert stored.size_bytes == 13
    assert await storage.get("org/doc/original") == b"%PDF-1.4 test"
    assert await storage.exists("org/doc/original")
    assert await storage.download_url("org/doc/original", filename="a.pdf", expires_s=60) is None
    assert await storage.delete_prefix("org/doc") == 1
    assert not await storage.exists("org/doc/original")
    assert await storage.delete_prefix("org/doc") == 0


@pytest.mark.parametrize(
    "key", ["../escape", "org/../../etc/passwd", "/abs/path", "a//b", "a/b\\c", ".hidden"]
)
async def test_local_rejects_unsafe_keys(tmp_path: Path, source: str, key: str) -> None:
    storage = LocalFileStorage(str(tmp_path / "store"))
    with pytest.raises(ValueError):
        await storage.put_file(key, source, "application/pdf")


def test_content_disposition_is_safe() -> None:
    header = content_disposition('evil"; filename="x.html\r\n.pdf')
    assert "\r" not in header and "\n" not in header
    assert header.startswith('attachment; filename="evil__ filename__x.html__.pdf";')
    assert "filename*=UTF-8''" in header


async def test_s3_roundtrip_versions_and_presigned_url(source: str) -> None:
    with mock_aws():
        await _s3_scenario(source)


async def _s3_scenario(source: str) -> None:
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket="docs")
    client.put_bucket_versioning(Bucket="docs", VersioningConfiguration={"Status": "Enabled"})
    storage = S3Storage("docs", region="us-east-1", kms_key_id=None)  # its own SigV4 client

    await storage.put_file("org/doc/original", source, "application/pdf")
    await storage.put_file("org/doc/original", source, "application/pdf")  # second version
    head = client.head_object(Bucket="docs", Key="org/doc/original")
    assert head["ServerSideEncryption"] == "AES256"
    assert await storage.get("org/doc/original") == b"%PDF-1.4 test"
    assert await storage.exists("org/doc/original")

    url = await storage.download_url("org/doc/original", filename="Q3 report.pdf", expires_s=60)
    assert url is not None and "X-Amz-Expires=60" in url and "response-content-disposition" in url

    assert await storage.delete_prefix("org/doc") == 2  # every version removed
    assert not await storage.exists("org/doc/original")
    assert client.list_object_versions(Bucket="docs").get("Versions") is None
