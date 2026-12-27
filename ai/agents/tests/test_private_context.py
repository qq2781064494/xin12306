"""本人资料在 API 内保持短期可见；历史提示不能形成新的授权或任务事实。"""

import asyncio
import json
import tempfile
import time
import unittest
from unittest.mock import AsyncMock

import httpx
import jwt
import sqlalchemy as sa

from benchmark.runtime import _Replay, _subject
from travel.api import create_app
from travel.common import uid
from travel.providers import ModelReply
from travel.storage import trips, receipts


class PrivateContext(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = dict(routes=[["A", "上海虹桥", "G2", "09:00", "11:20"],
                            ["B", "南京南", "G3", "10:00", "11:25"]])
        self.fixture = f = _Replay(temp.name, data)
        self.addCleanup(f.store.engine.dispose)
        f.seed(data)
        self.memo, self.kb, self.model = AsyncMock(), AsyncMock(), AsyncMock()
        self.memo.search.return_value = [dict(memory_id="m1", content="平常想晚出发")]
        self.kb.ask.return_value = dict(release_id="r1", citations=[dict(evidence_id="e1", document_id="d1",
                                              version_id="v1", quote="无需换站")])
        self.app = create_app(f.store, f, None, f.secret, simulated=True, model=self.model,
                              memo=self.memo, knowledge=self.kb)

    async def request(self, kind, allow=False, actor="A"):
        f = self.fixture
        now = int(time.time())
        assertion = jwt.encode(dict(sub=_subject(actor), aud="xin12306-agent", iat=now, exp=now + 30), f.secret, algorithm="HS256")
        headers = {"X-Agent-Assertion": assertion, "X-Operation-Id": uid()}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://offline") as http:
            return await http.post(f"/agent-api/trips/{f.tid}/me/context", headers=headers, json={
                "scope_id": f.sid, "kind": kind, "target": "workspace", "query": "本次行程",
                "credential": "private-credential", "allow_model": allow})

    async def test_authorized_evidence_never_enters_task_or_consent(self):
        reply = await self.request("rule")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()["items"][0]["text"], "无需换站")
        self.model.complete.assert_not_called()
        self.memo.search.assert_not_called()
        self.assertEqual(self.kb.ask.await_args.kwargs["member_id"], _subject("A"))
        with self.fixture.store.transaction() as tx:
            self.assertNotIn("无需换站", json.dumps(tx.conn.scalar(sa.select(trips.c.state)), ensure_ascii=False))
            self.assertEqual(tx.conn.execute(sa.select(receipts)).all(), [])
        self.assertEqual((await self.request("rule", True, "D")).status_code, 404)
        self.assertEqual(self.kb.ask.await_count, 1)

    async def test_model_selection_cannot_overwrite_explicit_preference(self):
        self.model.complete.return_value = ModelReply(json.dumps({"selections": [
            dict(field="prefer_late", source="S1", value="true")]}))
        response = await self.request("memory", True)
        self.assertEqual(response.json()["recommendations"], [])
        self.assertNotIn("private-credential", str(self.model.complete.await_args))
        self.assertEqual(self.model.complete.await_count, 1)
        self.kb.ask.assert_not_called()

    async def test_revocation_during_query_suppresses_late_output(self):
        started, finish = asyncio.Event(), asyncio.Event()
        async def waiting(*args, **kwargs):
            started.set()
            await finish.wait()
            return [dict(memory_id="one", content="不可外传")]
        self.memo.search.side_effect = waiting
        task = asyncio.create_task(self.request("memory", True))
        await asyncio.wait_for(started.wait(), 2)
        await self.fixture.request("A", "pause", "pausing")
        finish.set()
        response = await task
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("不可外传", response.text)
        self.model.complete.assert_not_called()
