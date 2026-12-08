"""Defensive capability tests using the real local transport and a temp store."""
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
READ_TOOLS = {"search_documents", "read_pinned_memory", "recall_memory", "search_graph_memory"}
OPERATOR_TOOLS = {
    "analyze_private_chat", "propose_pinned_memory", "update_rolling_summary",
    "write_graph_memory", "index_document", "delete_document",
}


def environment(tmp_path):
    return {"PATH": os.defpath, "HOME": str(tmp_path), "KALKI_MEMORY_DB": str(tmp_path / "fixture.sqlite"),
            "QDRANT_URL": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [None, "read_only", "local_operator"])
async def test_local_mcp_tool_set_respects_launcher_profile(tmp_path, profile):
    env = environment(tmp_path)
    if profile is not None:
        env["KALKI_MCP_PROFILE"] = profile
    child = StdioServerParameters(command=sys.executable, args=["-E", "-m", "backend.memory_mcp"],
                                  cwd=ROOT, env=env)
    async with stdio_client(child) as (read, write), ClientSession(
            read, write, read_timeout_seconds=timedelta(seconds=6)) as session:
        await session.initialize()
        tools = await session.list_tools()
        expected = READ_TOOLS | (OPERATOR_TOOLS if profile == "local_operator" else set())
        assert {tool.name for tool in tools.tools} == expected
        if profile != "local_operator":
            # An omitted mutation is rejected at dispatch, not just hidden from listing.
            response = await session.call_tool("index_document", {
                "document_id": "fixture-only", "source_uri": "fixture://kalki",
                "content": "kalkiregressionmarker",
            })
            assert response.isError


def test_local_mcp_unknown_profile_stops_before_opening_db(tmp_path):
    env = environment(tmp_path)
    result = subprocess.run([sys.executable, "-E", "-m", "backend.memory_mcp"], cwd=ROOT,
                            env={**env, "KALKI_MCP_PROFILE": "invalid-test-profile"},
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8)
    assert result.returncode != 0
    assert "Unsupported KALKI_MCP_PROFILE" in result.stderr
    assert not Path(env["KALKI_MEMORY_DB"]).exists()


def test_default_graph_startup_does_not_provision_collection(monkeypatch):
    import memory_mcp
    import qdrant_client

    observed = []
    monkeypatch.setenv("QDRANT_URL", "fixture-only")
    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda **kwargs: object())

    class FixtureGraph:
        def __init__(self, *_args, **_kwargs):
            pass

        def ensure_collection(self):
            observed.append("created")

    monkeypatch.setattr(memory_mcp, "QdrantGraphMemory", FixtureGraph)
    assert isinstance(memory_mcp._configure_graph(memory_mcp.READ_ONLY), FixtureGraph)
    assert observed == []
    assert isinstance(memory_mcp._configure_graph(memory_mcp.LOCAL_OPERATOR), FixtureGraph)
    assert observed == ["created"]
