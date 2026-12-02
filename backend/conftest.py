import pytest


@pytest.fixture(autouse=True)
def configure_test_bearer_token(monkeypatch):
    monkeypatch.setenv("SANDBOX_BEARER_TOKEN", "integration-test-token-only-1234567890")
    monkeypatch.setenv("KALKI_MEMORY_APPROVAL_TOKEN", "integration-approval-token-only-1234567890")
