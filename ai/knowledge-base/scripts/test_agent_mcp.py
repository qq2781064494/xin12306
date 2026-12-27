"""同行 Agent 和 KB 两端真实 MCP 协议互通；只在临时目录发布合成的私有文档。"""

import asyncio
import json
import sys
import unittest
from contextlib import asynccontextmanager
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from kb_access import AccessStore
from kb_document_icm import check_draft, prepare
from kb_document_runtime import DOCUMENT_CACHE
from kb_document_search import publish_demo
from kb_documents import library
from kb_http_access import install_access
from kb_mcp_transport import install_mcp

# 跨模块协议测试可加载实际客户端；KB 业务服务本身不依赖 Agent 工程或其数据库。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agents"))
from travel.mcp_clients import KnowledgeClient, ToolError  # noqa: E402


class AgentMcp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.addCleanup(DOCUMENT_CACHE.clear, self.root)
        self.access = AccessStore(self.root)
        # 不导入 document_server 的默认实例；只装配相同的鉴权中间件和 MCP 传输。
        self.app = FastAPI()
        install_access(self.app, self.access)
        install_mcp(self.app, self.access)
        self.credentials = {}
        for name, member in (("alice", "101"), ("bob", "202"), ("unbound", None)):
            self.access.create_principal(name, member_id=member)
            self.access.grant_space(name, "team", "write")
            self.credentials[name] = self.access.issue(name)

    def publish(self, name, content):
        with library(self.root, "team", create=True) as store:
            source = store.upload(name + ".md", BytesIO(content.encode()))
            actor = self.access.authenticate(self.credentials[name]["token"])
            self.access.register_document(actor, "team", source["document_id"])
            run = prepare(store, source["id"], document_ids={source["document_id"]})
            check_draft(store, run["run_id"])
            release = publish_demo(store, run["run_id"])
            return source["id"], release["release_id"]

    @asynccontextmanager
    async def connected(self):
        # 替换网络最后一跳，不替换 MCP 会话、工具目录、Bearer 验证、文档检索或响应投影。
        client = partial(httpx.AsyncClient, transport=httpx.ASGITransport(app=self.app))
        async with self.app.state.mcp_manager.run():
            with patch("travel.mcp_clients.httpx.AsyncClient", client):
                yield

    async def ask(self, name, member, *, space="team", path="/mcp"):
        connector = KnowledgeClient("http://127.0.0.1" + path, timeout=5)
        return await connector.ask(self.credentials[name]["token"], member_id=member, space=space,
                                   question="support reference")

    async def test_current_member_and_document_visibility_on_both_paths(self):
        alice, _ = self.publish("alice", "# Support\n\nThe support reference is ALPHA-111.")
        bob, release = self.publish("bob", "# Support\n\nThe support reference is BRAVO-222.")
        async with self.connected():
            first, second = await asyncio.gather(self.ask("alice", "101"), self.ask("bob", "202", path="/mcp/"))
        for result, version, own, other in ((first, alice, "ALPHA-111", "BRAVO-222"),
                                             (second, bob, "BRAVO-222", "ALPHA-111")):
            self.assertEqual(result["release_id"], release)
            self.assertEqual(result["coverage"], "unverified")
            self.assertEqual({c["version_id"] for c in result["citations"]}, {version})
            self.assertIn(own, result["citations"][0]["quote"])
            self.assertNotIn(other, json.dumps(result))
            self.assertNotIn("member_id", result)

    async def test_wrong_member_or_missing_space_never_sends_a_private_question(self):
        async with self.connected():
            for subject, space in (("202", "team"), ("101", "ungranted")):
                with self.assertRaisesRegex(ToolError, "AUTH"):
                    await self.ask("alice", subject, space=space)
        with self.access.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM audit_events WHERE action='tool.kb_ask'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM audit_events WHERE action='tool.kb_identity' "
                                        "AND verdict='denied'").fetchone()[0], 1)

    async def test_unbound_credentials_and_identity_override_have_no_access(self):
        async with self.connected():
            async with httpx.AsyncClient(base_url="http://127.0.0.1", follow_redirects=False) as client:
                async def rpc(actor, method, params):
                    token = self.credentials[actor]["token"]
                    reply = await client.post("/mcp", json=dict(jsonrpc="2.0", id=1, method=method, params=params),
                        headers={"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"})
                    self.assertEqual(reply.status_code, 200)
                    return reply.json()["result"]

                tools = await rpc("unbound", "tools/list", {})
                self.assertNotIn("kb_identity", {tool["name"] for tool in tools["tools"]})
                for actor, args in (("unbound", {"space": "team"}), ("alice", {"space": "team", "member_id": "202"})):
                    response = await rpc(actor, "tools/call", dict(name="kb_identity", arguments=args))
                    self.assertTrue(response["isError"])
                    self.assertNotIn("member_id", json.dumps(response))

    async def test_revocation_between_identity_and_query_is_effective(self):
        service = self.app.state.tools
        send = service.call

        def revoke_after_identity(context, name, args):
            result = send(context, name, args)
            if name == "kb_identity":
                self.access.revoke(context, context.credential_id)
            return result

        async with self.connected():
            with patch.object(service, "call", revoke_after_identity), self.assertRaises(ToolError):
                await self.ask("alice", "101")
        with self.access.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM audit_events WHERE action='knowledge.search'").fetchone()[0], 0)
