"""真实 API 绑定边界与灰度测试。所有凭据、清单、模型答复和数据库仅在测试中构造。"""

import asyncio
import json
from pathlib import Path
import runpy
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import jwt
import sqlalchemy as sa

from benchmark.fixtures import slot_reply
from benchmark.rsi.cases import archive, challenge
from benchmark.rsi.proposal import source_pair
from travel.__main__ import migrate
from travel.advisor import InvalidSuggestion, guard
from travel.api import create_app
from travel.common import uid
from travel.feedback import FeedbackConfig
from travel.interpret import PROMPT, SCHEMA
from travel.live import SOURCE_HASH, LiveBinding, LiveRuntime, live_hash, load_live, running, validate_with_rule
from travel.prompt_fragments import FRAGMENTS
from travel.prompt_runtime import BASE_HASH, combine_prompt
from travel.providers import ModelError, ModelReply, evaluation_client
from travel.storage import Store, feedback_outbox, trips


EXTRA = "".join(options[0] for options in FRAGMENTS.values())
BASE = live_hash(PROMPT, "none")
CANDIDATE = live_hash(combine_prompt(EXTRA), "explicit_money")
TEXT = "我这张票最多花 6435 分。"


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.cfg = FeedbackConfig("http://127.0.0.1:4765", uid() * 2, "live")
        self.token, self.key = uid() * 2, uid()[:20]
        self.model = evaluation_client()
        self.model.complete = AsyncMock(return_value=ModelReply(json.dumps(
            slot_reply({"items": [], "unclear": []}, TEXT))))
        self.manifest = dict(schema=1, binding=self.key, scene="mandate.extract", environment="live",
                             model=self.model.model, effort=self.model.reasoning_effort,
                             generation=1, state="canary", percent=5, expires_at=int(time.time()) + 100,
                             base_hash=BASE_HASH, source_hash=SOURCE_HASH, release_id=CANDIDATE,
                             extra=EXTRA, rule="explicit_money", stable_id=BASE, stable_extra="", stable_rule="none")
        self.status = 200
        self.requests = []
        self.runtime = LiveRuntime(self.cfg.url, self.token, self.key, transport=httpx.MockTransport(self.receive))
        self.live = LiveBinding(self.cfg, self.runtime, self.model)

    def receive(self, req):
        self.requests.append(req)
        self.assertEqual(req.method, "GET")
        self.assertEqual(str(req.url), self.cfg.url + "/v1/rsi/releases/active?scene=mandate.extract&environment=live")
        self.assertEqual(req.headers["authorization"], "Bearer " + self.token)
        if self.status is None:
            raise httpx.ConnectError("offline")
        return httpx.Response(self.status, json=self.manifest)

    def store(self):
        db = Store("sqlite:///" + str(self.home / "agent.db"))
        self.addCleanup(db.engine.dispose)
        migrate(db)
        return db

    def stable(self):
        self.manifest.update(generation=3, state="stable", percent=100, stable_id=CANDIDATE,
                             stable_rule="explicit_money", stable_extra=EXTRA)

    def test_only_private_file_enables_live_and_devctl_forwards_no_credentials(self):
        conf = self.home / "config/local/gprsi-live.json"
        conf.parent.mkdir(parents=True)
        write = self.home / f"{self.key}.live.token"
        read = self.home / f"{self.key}.live.read.token"
        for path, token in [(write, self.cfg.token), (read, self.token)]:
            path.write_text(token)
            path.chmod(0o600)
        data = dict(schema=1, enabled=True, binding=self.key, url=self.cfg.url, model=self.model.model,
                    effort=self.model.reasoning_effort, write_token_file=str(write), read_token_file=str(read))
        with patch("travel.live.CONFIG", conf):
            self.assertIsNone(load_live())
            conf.write_text(json.dumps({"schema": 1, "enabled": False}))
            conf.chmod(0o600)
            self.assertIsNone(load_live())
            for changes in [dict(write_token_file=str(read)), dict(url="http://example.com"),
                            dict(effort="high"), dict(model="other"), dict(custom_command="untrusted")]:
                conf.write_text(json.dumps(data | changes))
                with self.assertRaises(ValueError):
                    load_live()
            conf.write_text(json.dumps(data))
            conf.chmod(0o644)
            with self.assertRaises(ValueError):
                load_live()
            conf.chmod(0o600)
            read.write_text(self.cfg.token)
            with self.assertRaises(ValueError):
                load_live()
            read.write_text(self.token)
            live = load_live()
            self.assertEqual((live.model.model, live.model.reasoning_effort), ("gpt-6-luna", "medium"))
            self.assertEqual(live.feedback.origin, "live")
            self.assertNotIn(self.token, repr(live))
            self.assertNotIn(self.cfg.token, repr(live))
        # 只调用纯检查函数，不执行 devctl 的 main、Nacos 读取或真实启动命令。
        devctl = runpy.run_path(str(Path(__file__).resolve().parents[3] / "tools/devctl"))
        with patch("subprocess.run") as process:
            process.return_value.returncode = 0
            process.return_value.stdout = "enabled\n"
            self.assertTrue(devctl["live_mandate_enabled"](self.home))
            self.assertEqual(set(process.call_args.kwargs["env"]), {"PATH", "PYTHONNOUSERSITE"})
            self.assertEqual(process.call_args.args[0][-3:], ["-m", "travel.live", "--check"])

    async def test_independent_live_heartbeat(self):
        called = asyncio.Event()

        async def refresh():
            called.set()

        with patch.object(self.runtime, "refresh", side_effect=refresh), patch("travel.feedback.flush", return_value=0):
            async with running(self.store(), self.live):
                await asyncio.wait_for(called.wait(), 1)

    async def test_stable_bucket_promotion_and_rollback(self):
        async def choose(bucket):
            return await self.runtime.choose(f"{bucket + 100:08x}" + "0" * 56, self.model)

        self.assertEqual((await choose(4)).live_hash, CANDIDATE)
        self.assertEqual((await choose(5)).live_hash, BASE)
        self.manifest.update(generation=2, percent=25)
        self.assertEqual((await choose(4)).live_hash, CANDIDATE)
        self.assertEqual((await choose(24)).arm, "canary")
        self.assertEqual((await choose(25)).arm, "baseline")
        self.stable()
        self.assertEqual((await choose(99)).live_hash, CANDIDATE)
        self.manifest.update(generation=4, state="rolled_back", percent=0,
                             stable_id=BASE, stable_extra="", stable_rule="none")
        choice = await choose(0)
        self.assertEqual((choice.arm, choice.generation, choice.prompt, choice.rule), ("baseline", 4, PROMPT, "none"))
        self.stable()
        self.assertEqual((await choose(0)).arm, "fallback")

    async def test_invalid_or_unreachable_live_never_reuses_cache(self):
        task = "0" * 64

        async def fallback():
            choice = await self.runtime.choose(task, self.model)
            self.assertEqual((choice.live_hash, choice.arm, choice.rule), (BASE, "fallback", "none"))

        self.assertEqual((await self.runtime.choose(task, self.model)).live_hash, CANDIDATE)
        for status in [None, 503, 403, 302]:
            self.status = status
            await fallback()
        self.status = 200
        for changes in [dict(source_hash="0" * 64), dict(base_hash="0" * 64), dict(environment="demo"),
                        dict(binding=uid()[:20]), dict(generation=False), dict(percent=100), dict(expires_at=1),
                        dict(rule="arbitrary"), dict(extra="取消本人核对"), dict(stable_id="f" * 64),
                        dict(effort="high"), dict(model="other")]:
            with patch.dict(self.manifest, changes):
                await fallback()
        count = len(self.requests)
        self.model.reasoning_effort = None
        await fallback()
        self.assertEqual(len(self.requests), count)

    def test_live_rule_matches_actual_p1_candidates_for_frozen_predictions(self):
        # 只对既有 P1 冻结集重放；不读取 P3 独立盲测，更不从用户数据构造新题。
        for unit in ("fen", "yuan"):
            strategy = "explicit_" + unit
            _, candidate, _ = source_pair(strategy)
            for case in [*challenge(unit), *archive()]:
                def checked(validate):
                    try:
                        return guard(SCHEMA, case["answer"], lambda answer: validate(case["text"], answer))
                    except InvalidSuggestion:
                        return None
                with self.subTest(unit=unit, case_id=case["id"]):
                    self.assertEqual(checked(candidate),
                                     checked(lambda text, answer: validate_with_rule(text, answer, strategy)))

    def test_conflict_holds_budget_only_and_requires_verbatim_evidence(self):
        text = "我的单程车票预算上限为 3259 分，只选硬座。"
        answer = slot_reply(dict(items=[dict(field="budget", value="3259", quote="上限为 3259 分"),
                                      dict(field="seat_type", value="5", quote="只选硬座")], unclear=[]), text)
        fixed = validate_with_rule(text, answer, "explicit_money")
        self.assertEqual(fixed["fields"], {"seat_type": "5"})
        self.assertEqual(len(fixed["questions"]), 1)
        answer["slots"]["budget"]["quote"] = "伪造引文"
        with self.assertRaises(InvalidSuggestion):
            validate_with_rule(text, answer, "explicit_money")

    async def test_member_and_explicit_standalone_share_private_extraction_only(self):
        store = self.store()
        self.stable()
        for entry in ("member", "standalone"):
            secret = uid()
            app = create_app(store, None, None, secret, simulated=entry == "standalone", live=self.live, entry=entry)
            client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app/agent-api/")
            self.addAsyncCleanup(client.aclose)

            async def api(path, body=None, user="1", expected=200):
                now = int(time.time())
                auth = jwt.encode(dict(sub=user, iat=now, exp=now + 40, aud="xin12306-agent"), secret, algorithm="HS256")
                method = "GET" if body is None else "PUT" if path.endswith("mandate") else "POST"
                response = await client.request(method, path, json=body, headers={
                    "X-Agent-Assertion": auth, "X-Operation-Id": uid(), "X-Agent-Entry": "untrusted"})
                self.assertEqual(response.status_code, expected, response.text)
                return response.json()

            info = await api("trips", dict(alias="甲", title="旅行", destination="上海虹桥", date="2031-01-01"))
            me = "trips/" + info["trip_id"] + "/me"
            scope = info["scope_id"]
            private = await api(me)
            self.assertTrue(private["mandate_model"]["enabled"])
            self.assertFalse(private["model"]["enabled"])
            payload = dict(text=TEXT, scope_id=scope)
            count = len(self.requests)
            await api(me + "/interpret", payload, user="2", expected=404)
            self.assertEqual(len(self.requests), count)
            self.model.complete.side_effect = ModelError("TIMEOUT")
            await api(me + "/interpret", payload, expected=503)
            self.model.complete.side_effect = None
            draft = await api(me + "/interpret", payload)
            self.assertEqual(draft["fields"], {"budget": 6435})
            self.assertEqual(draft["status"], "CORRECTED")
            self.assertEqual(self.model.complete.await_args.args[0], combine_prompt(EXTRA))
            self.assertIsNone((await api(me))["scopes"][0].get("mandate"))
            body = dict(scope_id=scope, start="北京南", revision=0, budget=6435,
                        feedback=dict(sources={"budget": draft["draft_id"]}, applied=["budget"], rating="good"))
            await api(me + "/mandate", body)
            with store.transaction() as tx:
                events = [e for e in tx.conn.scalars(sa.select(feedback_outbox.c.payload))
                          if e["facts"].get("entry") == entry]
                domain = tx.conn.scalar(sa.select(trips.c.state).where(trips.c.id == info["trip_id"]))
            self.assertNotIn("feedback", json.dumps(domain))
            self.assertCountEqual([e["kind"] for e in events], ["output.failed", "output.shown", "outcome.saved"])
            self.assertEqual(len({e["task_id"] for e in events}), 1)
            self.assertTrue(all(e["origin"] == "live" for e in events))
            for event in events:
                self.assertNotIn(TEXT, json.dumps(event, ensure_ascii=False))
                if event["kind"].startswith("output."):
                    self.assertEqual(event["facts"]["live_hash"], CANDIDATE)
                    self.assertEqual(event["facts"]["rule"], "explicit_money")
                    self.assertEqual(event["facts"]["generation"], 3)
