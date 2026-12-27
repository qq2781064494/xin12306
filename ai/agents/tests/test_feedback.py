"""真实 HTTP 应用和迁移；用明确标识的固定模型响应覆盖反馈信任边界与失败重试。"""

import json
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import jwt
import sqlalchemy as sa

from benchmark.fixtures import slot_reply
from travel.__main__ import migrate
from travel.api import create_app
from travel.budget_evidence import budget_evidence
from travel.common import uid
from travel.feedback import FeedbackConfig, flush
from travel.providers import ModelClient, ModelReply
from travel.prompt_runtime import BASE_HASH
from travel.storage import Store, feedback_outbox as box, trips

TEXT = "报销系统以分记，给我的单程车票额度上限是 26805 分。只选软卧。"


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = int(time.time())
        self.store = Store("sqlite:///" + temp.name + "/agent.db", clock=lambda: self.now)
        self.addCleanup(self.store.engine.dispose)
        migrate(self.store)
        self.secret = uid()
        self.cfg = FeedbackConfig("http://127.0.0.1:4765", uid(), origin="test")
        self.model = ModelClient(model="test-model")
        self.model.complete = AsyncMock()
        app = create_app(self.store, None, None, self.secret, simulated=True, model=self.model, feedback=self.cfg)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local/agent-api/")
        self.addAsyncCleanup(self.http.aclose)
        created = await self.call("trips", dict(alias="甲", title="出行", date="2031-01-01", destination="上海虹桥"))
        self.trip, self.sid = "trips/" + created["trip_id"], created["scope_id"]

    async def call(self, path, body, *, who="1", op=None, status=200):
        now = int(time.time())
        token = jwt.encode(dict(sub=who, aud="xin12306-agent", iat=now, exp=now + 30), self.secret, algorithm="HS256")
        r = await self.http.request("PUT" if path.endswith("/mandate") else "POST", path, json=body,
                                    headers={"X-Agent-Assertion": token, "X-Operation-Id": op or uid()})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    async def draft(self, text=TEXT, items=None, op=None):
        data = slot_reply(dict(items=items or [], unclear=[]), text)
        self.model.complete.return_value = ModelReply(json.dumps(data), 100, 20, 15)
        result = await self.call(self.trip + "/me/interpret", dict(scope_id=self.sid, text=text), op=op)
        return result["draft_id"]

    async def save(self, draft, who="1", revision=0, op=None, **kwargs):
        feedback = dict(sources={"budget": draft}, applied=[], rating="bad", reason="misunderstood") | kwargs
        return await self.call(self.trip + "/me/mandate", dict(scope_id=self.sid, start="北京南", revision=revision,
                               budget=26805, feedback=feedback), who=who, op=op)

    def events(self, kind):
        with self.store.transaction() as tx:
            return [p for p in tx.conn.scalars(sa.select(box.c.payload)) if p["kind"] == kind]

    async def test_interpret_retry_and_confirmed_omission(self):
        op, save_op = uid(), uid()
        draft = await self.draft(op=op)
        self.assertEqual(await self.draft(op=op), draft)
        self.model.complete.assert_awaited_once()
        await self.save(draft, op=save_op)
        await self.save(draft, op=save_op)
        shown, = self.events("output.shown")
        saved, = self.events("outcome.saved")
        self.assertEqual((shown["output_id"], saved["target_output_id"]), (draft, draft))
        self.assertEqual(shown["task_id"], saved["task_id"])
        self.assertEqual(shown["facts"]["budget_state"], "ABSENT")
        self.assertEqual(shown["facts"]["evidence"], {"unit": "fen", "cents": 26805})
        self.assertEqual(saved["facts"]["saved"], {"budget": 26805})
        self.assertEqual(saved["facts"]["applied_fields"], [])
        with self.store.transaction() as tx:
            state = tx.conn.scalar(sa.select(trips.c.state))
            self.assertNotIn(draft, json.dumps(state))
        raw = json.dumps([shown, saved], ensure_ascii=False)
        for private in (TEXT, self.secret, self.cfg.token, self.sid, "北京南"):
            self.assertNotIn(private, raw)

    async def test_stale_foreign_and_expired_drafts_do_not_block_save(self):
        invite = await self.call(self.trip + "/invitations", {})
        await self.call("invitations/" + invite["invitation_id"] + "/accept", {"alias": "乙"}, who="2")
        draft = await self.draft()
        await self.save(draft, who="2")
        self.assertEqual(len(self.events("outcome.saved")), 0)
        await self.save(draft)
        await self.save(draft, revision=1)
        old = await self.draft()
        self.now += 86401
        self.assertEqual((await self.save(old, revision=2))["revision"], 3)
        self.assertEqual(len(self.events("outcome.saved")), 1)

    async def test_multiple_drafts_preserve_field_sources(self):
        budget = await self.draft()
        other = await self.draft("从北京南出发，只坐直达", [
            dict(field="start", value="北京南", quote="北京南"),
            dict(field="transfer", value="false", quote="只坐直达")])
        await self.save(budget, sources={"budget": budget, "transfer": other, "start": other},
                        applied=["transfer"], latest_draft_id=other)
        saved = {x["target_output_id"]: x["facts"] for x in self.events("outcome.saved")}
        self.assertEqual(saved[budget]["saved"], {"budget": 26805})
        self.assertNotIn("rating", saved[budget])
        # 等待期本人已经覆盖的 start 不算作采纳；显式 false 是可比较的值。
        self.assertEqual(saved[other]["saved"], {"transfer": False})
        self.assertEqual(saved[other]["rating"], "bad")

    async def test_outbox_retries_unacknowledged_ids_only(self):
        draft = await self.draft()
        await self.save(draft)
        batches = []

        def responder(req):
            self.assertEqual(req.headers["authorization"], "Bearer " + self.cfg.token)
            ids = [event["event_id"] for event in json.loads(req.content)]
            batches.append(ids)
            status = "accepted" if len(batches) == 1 else "duplicate"
            return httpx.Response(200, json=dict(ok=True, receipts=[dict(event_id=ids[0], status=status)]))

        transport = httpx.MockTransport(responder)
        client = httpx.AsyncClient
        with patch("travel.feedback.httpx.AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)):
            self.assertEqual(await flush(self.store, self.cfg), 1)
            self.assertEqual(await flush(self.store, self.cfg), 0)
            self.now += 6
            self.assertEqual(await flush(self.store, self.cfg), 1)
            self.assertEqual(await flush(self.store, self.cfg), 0)
        self.assertEqual(batches[1], [batches[0][1]])

    async def test_failure_only_records_category_and_deduplicates(self):
        self.model.complete.return_value = ModelReply("invalid")
        op = uid()
        for _ in range(2):
            await self.call(self.trip + "/me/interpret", dict(scope_id=self.sid, text=TEXT), op=op, status=422)
        failed, = self.events("output.failed")
        # 失败附带版本指纹便于识别灰度退化；不允许附带错误正文或模型输出。
        self.assertRegex(failed["facts"].pop("source_hash"), r"^[0-9a-f]{64}$")
        self.assertEqual(failed["facts"], {"code": "INVALID_OUTPUT", "prompt_hash": BASE_HASH,
                                          "generation": 0, "arm": "baseline"})

    def test_only_explicit_single_ticket_evidence(self):
        self.assertEqual(budget_evidence("我的车票预算不得超过 0 元，只选二等座。"), {"unit": "yuan", "cents": 0})
        for text in ["我的单程车票预算上限为 26805 分钟", "我这张票最多花 12 积分", "大家合计900元。" + TEXT,
                     "我的单程车票预算上限为 2.8 分。", TEXT + "等等，换成100元", "我大概花 8 元"]:
            self.assertIsNone(budget_evidence(text))
