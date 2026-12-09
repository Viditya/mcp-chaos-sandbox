"""Integration coverage for the offline, fixed-target stdio MCP probe."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from scripts.probe_mcp_fixture import verify_read_tools, verify_search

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
        "read_only_tools": ["read_pinned_memory", "recall_memory", "search_documents", "search_graph_memory"],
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

@pytest.mark.parametrize("drift", ["extra", "missing", "duplicate", "next_page", "schema"])
def test_read_only_probe_fail_closed_on_tool_surface_drift(drift):
    tools = [
        Tool(name=n, inputSchema={
            "type": "object", "required": ["query"],
            "properties": {"query": {"type": "string"}, "namespace": {"type": "string"}},
        })
        for n in ("read_pinned_memory", "recall_memory", "search_documents", "search_graph_memory")
    ]
    cursor = None
    if drift == "extra":
        tools.append(Tool(name="index_document", inputSchema={"type": "object"}))
    elif drift == "missing":
        tools.pop()
    elif drift == "duplicate":
        tools.append(tools[0])
    elif drift == "next_page":
        cursor = "fixture-page-2"
    else:
        tools[2].inputSchema["required"] = []
    with pytest.raises(RuntimeError, match="read-only"):
        verify_read_tools(ListToolsResult(tools=tools, nextCursor=cursor))
