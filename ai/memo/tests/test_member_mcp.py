"""受限 Memo 协议测试：真实 Agent 客户端、HTTP 服务和 SQL 过滤，授权存储使用受控替身。"""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import uvicorn

from app.adapters import member_mcp
from app.db.models.memory import Memory
from app.ops.service import MemoOpsService


class GrantStore:
    """不连接 Redis；可在测试中让授权后端故障，不模拟任何 MCP 实现。"""

    def __init__(self):
        self.keys = {}
        self.failed = False

    def set(self, key, value, *, ex, nx):
        assert nx and 0 < ex <= 3600
        if key in self.keys:
            return False
        self.keys[key] = value
        return True

    def delete(self, key):
        self.keys.pop(key, None)

    def get(self, key):
        if self.failed:
            raise ConnectionError("sensitive endpoint")
        return self.keys.get(key)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@pytest.fixture
def ops(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "memo.db"))
    Memory.__table__.create(engine)
    with Session(engine) as db:
        for row_id, member, private, content, status in [
            (1, "101", "trip-a", "出行偏好：二等座", "active"),
            (2, "102", "trip-a", "出行偏好：靠窗", "active"),
            (3, "101", "trip-b", "出行偏好：晚班车", "active"),
            (4, "101", None, "出行偏好：跨会话记录", "active"),
            (5, "101", "trip-a", "出行偏好：旧版本", "superseded"),
            (6, "101", "trip-a", "出行偏好：" + "过长" * 2000, "active"),
        ]:
            db.add(Memory(id=row_id, user_id=member, session_id=private, content=content,
                          memory_type="preference", status=status, source_refs={"private": "not-returned"}))
        db.commit()

    @asynccontextmanager
    async def factory():
        # 此处只替换异步驱动，交给 SQLite 执行真实的 SQLAlchemy 查询和过滤条件。
        with Session(engine) as db:
            async def execute(statement):
                return db.execute(statement)

            yield SimpleNamespace(execute=execute)

    try:
        yield MemoOpsService(memo_service=SimpleNamespace(_session_factory=factory, kernel=None))
    finally:
        engine.dispose()


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="on"))
        running = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if running.done():
                        await running
                        raise RuntimeError("Memo HTTP 服务未启动")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            await asyncio.wait_for(running, timeout=5)


def test_grant_cli_never_prints_bearer(tmp_path, monkeypatch, capsys):
    grants, target = GrantStore(), tmp_path / "private.json"
    monkeypatch.setattr(member_mcp, "get_redis_connection", lambda: grants)
    monkeypatch.setattr(sys, "argv", ["member_mcp", "issue", "--user-id", "101", "--session-id", "trip-a",
                                     "--output", str(target)])
    member_mcp.main()
    issued = json.loads(target.read_text())
    assert target.stat().st_mode & 0o777 == 0o600
    assert issued["accessToken"] not in capsys.readouterr().out + str(grants.keys)
    with pytest.raises(FileExistsError):
        member_mcp.main()
    assert len(grants.keys) == 1
    monkeypatch.setattr(sys, "argv", ["member_mcp", "revoke", "--grant-id", issued["grantId"]])
    member_mcp.main()
    assert not grants.keys


def test_grant_without_exact_member_and_session_or_bounded_expiry_is_refused():
    store = GrantStore()
    grants = member_mcp.MemberGrants(store)
    for member, session, ttl in [("101", "", 60), ("101", "   ", 60), ("", "trip-a", 60),
                                 ("102", "trip-a", 0), ("102", "trip-b", 3601)]:
        with pytest.raises(ValueError):
            grants.issue(member, session, ttl)
    assert not store.keys


@pytest.mark.asyncio
async def test_real_agent_reads_only_active_memories_in_its_own_session(ops, monkeypatch):
    # 同仓库互通测试使用真实 Agent 适配器。应用启动时不依赖任何 Agent 包。
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "agents"))
    from travel.mcp_clients import MemoClient, ToolError

    store, now = GrantStore(), 100
    grants = member_mcp.MemberGrants(store, clock=lambda: now)
    a = grants.issue("101", "trip-a", 10)
    b = grants.issue("102", "trip-a", 30)
    other = grants.issue("101", "trip-b", 30)
    async with serve(member_mcp.create_member_app(grants, ops)) as url:
        client = MemoClient(url, subject_bound=True)

        async def search(grant, member="101", session="trip-a"):
            return await client.search(grant["accessToken"], member_id=member, session_id=session, query="出行偏好")

        results = await asyncio.gather(search(a), search(b, "102"), search(other, session="trip-b"))
        assert results == [[{"memory_id": "1", "content": "出行偏好：二等座"}],
                           [{"memory_id": "2", "content": "出行偏好：靠窗"}],
                           [{"memory_id": "3", "content": "出行偏好：晚班车"}]]
        for member, session in (("102", "trip-a"), ("101", "trip-b")):
            with pytest.raises(ToolError, match="AUTH"):
                await search(a, member, session)

        now += 10
        with pytest.raises(ToolError, match="AUTH"):
            await search(a)
        grants.revoke(b["grantId"])
        with pytest.raises(ToolError, match="AUTH"):
            await search(b, "102")

        old = ops.memory_search

        async def revoke_during_lookup(**kwargs):
            data = await old(**kwargs)
            grants.revoke(other["grantId"])
            return data

        monkeypatch.setattr(ops, "memory_search", revoke_during_lookup)
        with pytest.raises(ToolError, match="AUTH"):
            await search(other, session="trip-b")


@pytest.mark.asyncio
async def test_member_endpoint_has_no_internal_tools_and_fails_closed(ops):
    store = GrantStore()
    grants = member_mcp.MemberGrants(store)
    auth = "Bearer " + grants.issue("101", "trip-a")["accessToken"]
    async with serve(member_mcp.create_member_app(grants, ops)) as url, httpx.AsyncClient(trust_env=False) as http:
        assert (await http.post(url)).status_code == 401
        assert (await http.post(url, headers=[("Authorization", auth)] * 2)).status_code == 401
        http.headers["Authorization"] = auth
        async with streamable_http_client(url, http_client=http) as (read, write, _), ClientSession(read, write) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            assert [t.name for t in tools] == ["memo_memory_search"]
            assert tools[0].annotations.readOnlyHint and not tools[0].annotations.destructiveHint
            assert (await client.call_tool("memo_before_turn", {})).isError
            result = await client.call_tool("memo_memory_search", {
                "query": "出行偏好", "user_id": "101", "session_id": "trip-a", "limit": 5})
            assert not result.isError
            assert set(result.structuredContent["items"][0]) == {"memory_id", "user_id", "session_id", "content"}
            assert "not-returned" not in str(result)
        store.failed = True
        response = await http.post(url)
        assert response.status_code == 503 and "sensitive" not in response.text
        assert response.headers["Cache-Control"] == "no-store"
