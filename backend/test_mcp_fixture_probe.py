"""Integration coverage for the offline, fixed-target stdio MCP probe."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from mcp.types import CallToolResult, TextContent
from scripts.probe_mcp_fixture import verify_search

ROOT = Path(__file__).resolve().parents[1]


def test_offline_probe_uses_real_stdio_and_never_uses_ambient_database(tmp_path):
    unexpected = tmp_path / "ambient.sqlite"
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.probe_mcp_fixture"], cwd=ROOT,
        env={"PATH": os.defpath, "HOME": str(tmp_path), "KALKI_MEMORY_DB": str(unexpected),
             "QDRANT_URL": "not-a-url"},
        capture_output=True, text=True, check=False, timeout=24,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report == {
        "status": "verified", "scope": "local_synthetic_stdio",
        "protocol_version": "2025-06-18", "server": "KALKI Memory OS",
        "tool": "search_documents", "document_id": "mcp-smoke-marker",
    }
    assert not unexpected.exists()


@pytest.mark.parametrize("result", [
    CallToolResult(isError=True, content=[]),
    CallToolResult(content=[]),
    CallToolResult(content=[TextContent(type="text", text='{"document_id":"mcp-smoke-marker","namespace":"other"}')]),
])
def test_probe_does_not_treat_missing_or_wrong_evidence_as_verified(result):
    with pytest.raises(RuntimeError):
        verify_search(result)
