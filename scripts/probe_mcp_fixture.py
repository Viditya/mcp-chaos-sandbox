"""Smoke-test the existing Memory OS over local MCP stdio with synthetic data.

Run as python -m scripts.probe_mcp_fixture from the repository root.
This is not a readiness check for a deployed host or connector.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, ListToolsResult, TextContent

from backend.knowledge_index import LocalKnowledgeIndex


NAMESPACE = "mcp_smoke"
DOCUMENT = "mcp-smoke-marker"
MARKER = "kalkismokemarker Offline fixture"
SOURCE = "fixture://kalki/mcp-smoke"
ROOT = Path(__file__).resolve().parents[1]

# Deliberately independent of server registration. A new tool requires review
# before it can be accepted by the fixture probe.
EXPECTED_READ_TOOLS = ("read_pinned_memory", "recall_memory", "search_documents", "search_graph_memory")


def verify_read_tools(result: ListToolsResult) -> list[str]:
    names = sorted(tool.name for tool in result.tools)
    if result.nextCursor is not None or names != list(EXPECTED_READ_TOOLS):
        raise RuntimeError("The read-only MCP tool list is incomplete or unexpected.")
    schema = next(tool.inputSchema for tool in result.tools if tool.name == "search_documents")
    if "query" not in schema.get("required", []) or "namespace" not in schema.get("properties", {}):
        raise RuntimeError("The read-only fixture tool input contract did not match.")
    return names


def verify_search(result: CallToolResult) -> None:
    if result.isError:
        raise RuntimeError("Read-only MCP search returned an error.")
    payload = result.structuredContent
    if payload is None:
        if len(result.content) != 1 or not isinstance(result.content[0], TextContent):
            raise RuntimeError("Unexpected MCP search payload.")
        # The pinned FastMCP server encodes each legacy result row as a text block.
        payload = [json.loads(result.content[0].text)]
    elif isinstance(payload, dict):
        payload = payload.get("result")
    expected = {
        "document_id": DOCUMENT, "source_uri": SOURCE, "namespace": NAMESPACE,
        "content_hash": hashlib.sha256(MARKER.encode("utf-8")).hexdigest(),
    }
    if (not isinstance(payload, list) or len(payload) != 1
            or not isinstance(payload[0], dict)
            or any(payload[0].get(key) != value for key, value in expected.items())):
        raise RuntimeError("MCP search did not return exactly the expected fixture and provenance.")


async def probe() -> dict[str, str | list[str]]:
    with TemporaryDirectory(prefix="kalki-mcp-smoke-") as directory:
        database = str(Path(directory) / "fixture.sqlite")
        index = LocalKnowledgeIndex(database)
        index.index(DOCUMENT, SOURCE, MARKER, {"namespace": NAMESPACE})
        index.index("other-namespace", "fixture://other", MARKER, {"namespace": "different_namespace"})

        # Absolute interpreter and fixed argv; no caller-supplied command, DB, scopes or target.
        # Stdio SDK passes only its base environment allowlist plus these overrides.
        child = StdioServerParameters(command=sys.executable, args=["-E", "-m", "backend.memory_mcp"], cwd=ROOT,
                                      env={"KALKI_MEMORY_DB": database, "QDRANT_URL": "", "KALKI_MCP_PROFILE": "read_only",
                                           "HOME": directory, "USERPROFILE": directory, "PATH": os.defpath})
        with anyio.fail_after(12):
            async with stdio_client(child) as (read, write), ClientSession(read, write) as session:
                initialized = await session.initialize()
                if (initialized.serverInfo.name != "KALKI Memory OS" or not initialized.protocolVersion
                        or initialized.capabilities.tools is None):
                    raise RuntimeError("Unexpected MCP server identity or capabilities.")
                read_only_tools = verify_read_tools(await session.list_tools())
                response = await session.call_tool("search_documents", {
                    "query": "kalkismokemarker", "namespace": NAMESPACE, "limit": 2,
                })
                verify_search(response)
        return {"status": "verified", "scope": "local_synthetic_stdio", "protocol_version": initialized.protocolVersion,
                "server": initialized.serverInfo.name, "tool": "search_documents", "document_id": DOCUMENT, "read_only_tools": read_only_tools}


if __name__ == "__main__":
    print(json.dumps(anyio.run(probe), sort_keys=True))
