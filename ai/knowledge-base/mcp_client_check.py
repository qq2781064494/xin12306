"""Verify the running service with the official client; never print bearer credentials."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(args):
    token = json.loads(args.credential_file.read_text())["token"]
    headers = {"Authorization": "Bearer " + token}
    async with httpx.AsyncClient(headers=headers, timeout=30) as http:
        async with streamable_http_client(args.url.rstrip("/") + "/mcp/", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                health = await session.call_tool("health", {})
                report = {"tools": [t.name for t in tools.tools], "health": health.structuredContent}
                if args.space and args.question:
                    result = await session.call_tool("kb_ask", {"space": args.space, "question": args.question})
                    if args.full:
                        report["retrieval"] = result.structuredContent
                    else:
                        payload = result.structuredContent or {}
                        data = payload.get("data", {})
                        report["retrieval"] = {"status": payload.get("status"), "citations": len(data.get("citations", [])),
                                               "rounds": len(data.get("trace", [])), "release_id": data.get("release_id")}
                print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Explicit service override for a test instance")
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--space")
    parser.add_argument("--question")
    parser.add_argument("--full", action="store_true", help="Include full source evidence and trace in output")
    args = parser.parse_args()
    if args.url is None:
        from xin_config import load
        args.url = load("knowledge").get("services.knowledge.url")
    asyncio.run(check(args))
