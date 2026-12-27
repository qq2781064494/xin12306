"""双入口使用相同会员身份和 SQLite；只使用随机测试签名与临时目录，不访问本机配置或网络。"""

import json
from pathlib import Path
import stat
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import jwt
import sqlalchemy as sa

from benchmark.fixtures import slot_reply
from travel import daily
from travel.common import uid
from travel.feedback import FeedbackConfig
from travel.live import LiveBinding, LiveRuntime
from travel.providers import ModelReply, evaluation_client
from travel.storage import feedback_outbox, jobs, trips


class DailyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.secret = uid() * 2
        assertion = self.root / "config/local/gprsi-assertion.key"
        assertion.parent.mkdir(parents=True)
        assertion.write_text(self.secret)
        assertion.chmod(0o600)
        self.enterContext(patch.object(daily, "ROOT", self.root))
        model = evaluation_client()
        model.complete = AsyncMock(return_value=ModelReply(json.dumps(
            slot_reply({"items": [], "unclear": []}, "未提及字段"))))
        config = FeedbackConfig("http://127.0.0.1:4765", uid() * 2, "live")
        # 断开优化器时回到原始提示，仍可提取和保存。禁止在测试时实际拉取本机服务清单。
        runtime = LiveRuntime(config.url, uid() * 2, uid()[:20],
                              transport=httpx.MockTransport(lambda req: httpx.Response(503)))
        self.enterContext(patch.object(daily, "load_live", return_value=LiveBinding(config, runtime, model)))
        self.open()

    def open(self):
        self.store = daily.open_store()
        self.addCleanup(self.store.engine.dispose)
        self.app = daily.daily_app(self.store)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://local/agent-api/")
        self.addAsyncCleanup(self.client.aclose)

    async def request(self, endpoint, body=None, *, who="1", standalone=False, expected=200):
        at = int(time.time())
        headers = {"X-Operation-Id": uid(), "Origin": "http://127.0.0.1:18028" if standalone else "http://localhost"}
        if who:
            headers["X-Agent-Assertion"] = jwt.encode(
                dict(sub=who, aud="xin12306-agent", iat=at, exp=at + 45), self.secret, algorithm="HS256")
        method = "GET" if body is None else "PUT" if endpoint.endswith(("mandate", "access")) else "POST"
        res = await self.client.request(method, endpoint, json=body, headers=headers)
        self.assertEqual(res.status_code, expected, res.text)
        return res.json()

    async def test_shared_identity_persistence_origin_and_privacy(self):
        await self.request("trips", who=None, standalone=True, expected=401)
        start = await self.request("trips", dict(title="同行", alias="甲", date="2031-01-01", destination="上海虹桥"))
        trip = "trips/" + start["trip_id"]
        scope = start["scope_id"]
        invite = await self.request(trip + "/invitations", {})
        await self.request("invitations/" + invite["invitation_id"] + "/accept", {"alias": "乙"}, who="2")
        me = trip + "/me"
        private = await self.request(me, standalone=True)
        self.assertEqual(private["mode"], "LOCAL_PLANNING")
        self.assertFalse(private["has_access"])
        self.assertTrue(private["mandate_model"]["enabled"])
        text = "我这张票最多花 27188 分。"
        query = dict(scope_id=scope, text=text)
        draft = await self.request(me + "/interpret", query, standalone=True)
        second = await self.request(me + "/interpret", query)
        self.assertNotEqual(draft["draft_id"], second["draft_id"])
        body = dict(scope_id=scope, revision=0, start="北京南", budget=27188, feedback=dict(
            sources={"budget": draft["draft_id"]}, applied=[], reason="misunderstood"))
        await self.request(me + "/mandate", body)
        with self.store.transaction() as tx:
            events = tx.conn.scalars(sa.select(feedback_outbox.c.payload)).all()
            self.assertEqual(tx.conn.scalar(sa.select(sa.func.count()).select_from(jobs)), 0)
            self.assertEqual(len({event["task_id"] for event in events}), 1)
            saved, = (e for e in events if e["kind"] == "outcome.saved")
            shown, = (e for e in events if e.get("output_id") == draft["draft_id"])
            self.assertEqual(saved["target_output_id"], draft["draft_id"])
            self.assertEqual(saved["facts"]["entry"], "member")
            self.assertEqual(shown["facts"]["entry"], "standalone")
            self.assertEqual(shown["facts"]["arm"], "fallback")
            self.assertNotIn(text, json.dumps(events, ensure_ascii=False))
        await self.client.aclose()
        self.store.engine.dispose()
        self.open()
        mine = (await self.request(me, standalone=True))["scopes"][0]
        self.assertEqual(mine["mandate"]["budget"], 27188)
        self.assertNotIn("查票", mine["todo"])
        self.assertIsNone((await self.request(me, who="2"))["scopes"][0]["mandate"])
        self.assertNotIn("27188", json.dumps(await self.request(trip, who="2")))
        self.assertEqual(stat.S_IMODE((self.root / "runtime/daily").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.root / "runtime/daily/trips.db").stat().st_mode), 0o600)

    async def test_ticketing_disabled_without_credentials_or_background_jobs(self):
        start = await self.request("trips", dict(title="同行", alias="甲", date="2031-01-01", destination="上海虹桥"))
        me = "trips/" + start["trip_id"] + "/me"
        scope = start["scope_id"]
        token = "tmcp_" + "x" * 43
        denied = await self.request(me + "/access", dict(access_token=token), expected=403)
        self.assertNotIn(token, str(denied))
        await self.request(me + "/mandate", dict(scope_id=scope, revision=0, start="北京南", access_token=token),
                           expected=403)
        await self.request("scopes/" + scope + "/proposals", dict(refresh=True, base_version=0), expected=403)
        await self.request("scopes/" + scope + "/booking-intents", {}, expected=404)
        with self.store.transaction() as tx:
            self.assertNotIn(token, json.dumps(tx.conn.scalar(sa.select(trips.c.state))))
            self.assertEqual(tx.conn.scalar(sa.select(sa.func.count()).select_from(jobs)), 0)
