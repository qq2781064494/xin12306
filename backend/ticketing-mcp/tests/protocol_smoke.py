"""Read-only protocol check using the project's pinned official Python MCP SDK."""

import argparse
import asyncio
import os

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(url):
    # The credential is transport-only, never a tool argument or printed diagnostic.
    token = os.environ["TICKETING_MCP_ACCESS_TOKEN"]
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=15) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                assert initialized.serverInfo.name == "xin12306-ticketing"
                tools = await session.list_tools()
                names = {tool.name for tool in tools.tools}
                assert "resolve_station" in names
                assert "submit_booking" not in names
                result = await session.call_tool("resolve_station", {"query": "shhq"})
                assert not result.isError
                assert result.structuredContent["sourceMode"] == "PROJECT_SIMULATED"
                print("MCP_PROTOCOL_OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8005/mcp")
    arguments = parser.parse_args()
    asyncio.run(check(arguments.url))
