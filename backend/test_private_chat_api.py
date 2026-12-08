import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.private_chat_engine import MAX_INPUT_CHARS

TOKEN = 'private-chat-test-token-12345678901234567890'

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('SANDBOX_BEARER_TOKEN', TOKEN)
    with TestClient(app) as test_client:
        yield test_client

def test_private_chat_endpoint_requires_bearer_token(client):
    response = client.post('/api/v1/private-chat/analyze', json={'text': '21/05/19, 10:07 pm - Ami: OYO'})
    assert response.status_code in (401, 403)

def test_private_chat_endpoint_redacts_by_default(client):
    response = client.post(
        '/api/v1/private-chat/analyze',
        headers={'Authorization': f'Bearer {TOKEN}'},
        json={'text': '21/05/19, 10:07 pm - Ami: call 9650117110 OYO'},
    )
    assert response.status_code == 200
    body = response.json()
    assert body['api_calls'] == 0
    assert body['redacted_before_analysis'] is True
    assert body['messages_parsed'] == 1
    assert '9650117110' not in str(body)

def test_private_chat_endpoint_can_preserve_text_when_explicitly_requested(client):
    response = client.post(
        '/api/v1/private-chat/analyze',
        headers={'Authorization': f'Bearer {TOKEN}'},
        json={'text': '21/05/19, 10:07 pm - Ami: call 9650117110', 'redact': False},
    )
    assert response.status_code == 200
    assert response.json()['redacted_before_analysis'] is False
    assert '9650117110' in str(response.json())

def test_private_chat_endpoint_rejects_empty_text(client):
    response = client.post(
        '/api/v1/private-chat/analyze',
        headers={'Authorization': f'Bearer {TOKEN}'},
        json={'text': ''},
    )
    assert response.status_code == 422

def test_private_chat_endpoint_processes_sensitive_text_without_uncensored_inference(client):
    response = client.post(
        '/api/v1/private-chat/analyze',
        headers={'Authorization': f'Bearer {TOKEN}'},
        json={'text': '21/05/19, 10:07 pm - Ami: explicit NSFW marker'},
    )
    assert response.status_code == 200
    body = response.json()
    assert body['status'] == 'processed'
    assert body['sensitivity']['sensitive_content_detected'] is True
    assert body['sensitivity']['scope'] == 'visible_text_only'
    assert body['api_calls'] == 0
    assert body['inference_policy']['sexual_activity_inference'] is False


def test_oversized_validation_does_not_echo_private_payload(client):
    oversized = 'x' * (MAX_INPUT_CHARS + 1)
    response = client.post(
        '/api/v1/private-chat/analyze',
        headers={'Authorization': f'Bearer {TOKEN}'},
        json={'text': oversized},
    )
    assert response.status_code == 422
    body_text = response.text
    assert len(body_text) < 1000
    assert oversized[:100] not in body_text


def test_validation_returns_only_fixed_no_store_error(client):
    sentinel = "synthetic-value-not-for-response"
    response = client.post(
        "/api/v1/private-chat/analyze",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"text": {"unexpected": sentinel}, "top_terms": sentinel},
    )
    assert response.status_code == 422
    assert response.headers.get("Cache-Control") == "no-store"
    assert response.json() == {"detail": [{"type": "invalid_request", "msg": "Request validation failed."}]}
    assert sentinel not in response.text
