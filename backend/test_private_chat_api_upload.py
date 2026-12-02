import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend import private_chat_api

TOKEN = "private-chat-test-token-12345678901234567890"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SANDBOX_BEARER_TOKEN", TOKEN)
    with TestClient(app) as test_client:
        yield test_client


def test_private_chat_upload_endpoint_accepts_text_file(client):
    response = client.post(
        "/api/v1/private-chat/upload",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("chat.txt", b"21/05/19, 10:07 pm - Ami: OYO", "text/plain")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["messages_parsed"] == 1
    assert body["file"]["filename"] == "chat.txt"
    assert body["file"]["files"][0]["kind"] == "text"


def test_private_chat_upload_endpoint_inventories_media_in_zip(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("chat.txt", "21/05/19, 10:07 pm - Ami: OYO")
        archive.writestr("photo.jpg", b"image")
    response = client.post(
        "/api/v1/private-chat/upload",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("chat.zip", buf.getvalue(), "application/zip")},
    )
    assert response.status_code == 200
    assert response.json()["file"]["media_files"] == 1


def test_private_chat_upload_stream_enforces_size_limit(client, monkeypatch):
    monkeypatch.setattr(private_chat_api, "MAX_INPUT_CHARS", 8)
    response = client.post(
        "/api/v1/private-chat/upload",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("large.txt", b"123456789", "text/plain")},
    )
    assert response.status_code == 413
    assert "upload limit" in response.json()["detail"]


def test_private_chat_upload_rejects_invalid_top_terms(client):
    response = client.post(
        "/api/v1/private-chat/upload?top_terms=101",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("chat.txt", b"21/05/19, 10:07 pm - Ami: OYO", "text/plain")},
    )
    assert response.status_code == 422


def test_private_chat_upload_hides_extracted_text_by_default(client):
    response = client.post(
        "/api/v1/private-chat/upload",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("chat.txt", b"21/05/19, 10:07 pm - Ami: OYO", "text/plain")},
    )
    assert response.status_code == 200
    assert "extracted_text" not in response.json()


def test_private_chat_upload_can_explicitly_return_processed_text(client):
    response = client.post(
        "/api/v1/private-chat/upload?include_text=true&redact=false",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("chat.txt", b"21/05/19, 10:07 pm - Ami: OYO", "text/plain")},
    )
    assert response.status_code == 200
    assert response.json()["extracted_text"] == "21/05/19, 10:07 pm - Ami: OYO"
    assert response.json()["file"]["text_source"] == "embedded_text"
