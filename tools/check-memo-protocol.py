#!/usr/bin/env python3
"""Check memory MCP without invoking models or changing stored memories."""

import asyncio
import json
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from xin_config import load


async def main():
    snapshot = load("memo")
    url = snapshot.get("services.memo.url") + snapshot.get("memo.server.path", "/mcp")
    async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                expected = {"memo_before_turn", "memo_after_turn", "memo_memory_search", "memo_conversation_search", "memo_drill_down_memory", "memo_memory_conflicts", "memo_graph_lineage"}
                names = {tool.name for tool in tools.tools}
                # Rejection occurs before DB access, extraction or model inference.
                reply = await session.call_tool("memo_after_turn", {"context_key":"invalid-config-smoke-context", "assistant_output":"fixture"})
                result = {"tool_count":len(names), "registration_matches": names == expected,
                          "unknown_context_rejected":reply.isError, "models_called":False}
                print(json.dumps(result))
                if names != expected or not reply.isError:
                    raise SystemExit(1)


asyncio.run(main())
