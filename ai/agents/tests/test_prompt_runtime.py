"""验证只读提示清单、稳定分流和出发站证明；只用本机替身，不调用真实模型或服务。"""

from hashlib import sha256
import json
import os
from pathlib import Path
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
from travel.common import uid
from travel.feedback import FeedbackConfig
from travel.interpret import PROMPT
from travel.prompt_fragments import FRAGMENTS
from travel.prompt_runtime import BASE_HASH, PromptRuntime, combine_prompt
from travel.providers import ModelError, ModelReply, evaluation_client
from travel.start_evidence import access_station
from travel.storage import Store, feedback_outbox as box

EXTRA = "".join(v[0] for v in FRAGMENTS.values())
PROMPT_HASH = sha256((PROMPT + "\n" + EXTRA).encode()).hexdigest()
ACCESS = "我从住处打车到长沙南乘火车，路上要 25 分钟，已算在内，列车最早 09:40 出发，最晚 13:15 到站。"


class PromptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = FeedbackConfig("http://127.0.0.1:4765", uid() * 2, "demo")
        self.token, self.binding = uid() * 2, uid()[:20]
        self.model = evaluation_client()
        self.manifest = dict(schema=1, binding=self.binding, scene="mandate.extract", environment="demo",
                             model=self.model.model, effort=self.model.reasoning_effort,
                             generation=1, state="canary", percent=5, expires_at=int(time.time()) + 100,
                             base_hash=BASE_HASH, release_id=PROMPT_HASH, extra=EXTRA)
        self.status = 200
        self.requests = []
        self.runtime = PromptRuntime(self.cfg.url, self.token, self.binding, transport=httpx.MockTransport(self.receive))

    def receive(self, request):
        self.requests.append(request)
        self.assertEqual(request.method, "GET")
        self.assertEqual(str(request.url), self.cfg.url + "/v1/rsi/releases/active?scene=mandate.extract&environment=demo")
        self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
        if self.status is None:
            raise httpx.ReadTimeout("offline")
        return httpx.Response(self.status, json=self.manifest)

    async def pick(self, bucket):
        # 稳定任务 ID 前 8 位对应十六进制原值，不能将百分位按 0–99 之外的范围分配。
        task_id = f"{bucket + 100:08x}" + "0" * 56
        return await self.runtime.choose(task_id, self.model)

    async def test_boundaries_and_rollback_do_not_resurrect_older_generation(self):
        self.assertEqual((await self.pick(4)).prompt, combine_prompt(EXTRA))
        self.assertEqual((await self.pick(5)).arm, "baseline")
        self.manifest.update(generation=2, percent=25)
        self.assertEqual((await self.pick(24)).arm, "canary")
        self.assertEqual((await self.pick(25)).prompt, PROMPT)
        prior = self.manifest.copy()
        self.manifest.update(generation=3, state="rolled_back", percent=0, extra="", release_id=BASE_HASH)
        rollback = await self.pick(4)
        self.assertEqual((rollback.generation, rollback.arm, rollback.prompt), (3, "baseline", PROMPT))
        self.manifest = prior
        self.assertEqual((await self.pick(4)).arm, "fallback")
        self.manifest["generation"] = 3
        self.assertEqual((await self.pick(4)).arm, "fallback")

    async def test_only_transient_offline_reuses_unexpired_cache(self):
        self.assertEqual((await self.pick(2)).arm, "canary")
        self.status = None
        self.assertEqual((await self.pick(2)).arm, "canary")
        with patch("travel.prompt_runtime.time.time", return_value=self.manifest["expires_at"]):
            self.assertEqual((await self.pick(2)).arm, "fallback")
        self.status = 200
        self.assertEqual((await self.pick(2)).arm, "canary")
        self.status = 403
        self.assertEqual((await self.pick(2)).arm, "fallback")
        self.status = None
        self.assertEqual((await self.pick(2)).prompt, PROMPT)

    async def test_unapproved_manifest_and_wrong_model_use_builtin(self):
        for invalid in [dict(binding=uid()[:20]), dict(model="other"), dict(effort="low"), dict(percent=100),
                        dict(base_hash="a" * 64), dict(environment="live"), dict(release_id="f" * 64),
                        dict(expires_at=int(time.time()) + 3600), dict(expires_at=0), dict(generation=True),
                        dict(extra="命令", release_id=sha256((PROMPT + "\n命令").encode()).hexdigest())]:
            with self.subTest(field=next(iter(invalid))), patch.dict(self.manifest, invalid):
                self.assertEqual((await self.pick(0)).arm, "fallback")
        count = len(self.requests)
        self.model.reasoning_effort = "low"
        self.assertEqual((await self.pick(0)).prompt, PROMPT)
        self.assertEqual(len(self.requests), count)

    def test_separate_credential_and_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"{self.binding}.read.token"
            path.write_text(self.token)
            path.chmod(0o644)
            with patch.dict(os.environ, GPRSI_RELEASE_TOKEN_FILE=str(path)):
                self.assertIsNone(PromptRuntime.from_env(FeedbackConfig(self.cfg.url, self.cfg.token, "live")))
                with self.assertRaises(ValueError):
                    PromptRuntime.from_env(self.cfg)
                path.chmod(0o600)
                self.assertEqual(PromptRuntime.from_env(self.cfg).binding, self.binding)
                path.write_text(self.cfg.token)
                with self.assertRaises(ValueError):
                    PromptRuntime.from_env(self.cfg)
        with self.assertRaises(ValueError):
            create_app(None, None, None, uid(), feedback=self.cfg, prompt_runtime=self.runtime)

    def test_ambiguous_or_reverse_transfer_is_not_evidence(self):
        self.assertEqual(access_station(ACCESS), "长沙南")
        for task in [ACCESS + "改成长沙站吧。", ACCESS.replace("我从", "小陈从"),
                     ACCESS.replace("长沙南", "长沙南或长沙"), ACCESS.replace("长沙南", "机场"),
                     "我从南京南打车到酒店要 25 分钟，已算在内，列车最早 09:40 出发。"]:
            self.assertIsNone(access_station(task))

    async def test_real_asgi_failure_and_local_station_proof(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = Store("sqlite:///" + temporary.name + "/agent.db")
        self.addCleanup(store.engine.dispose)
        migrate(store)
        secret = uid()
        app = create_app(store, None, None, secret, simulated=True, model=self.model,
                         feedback=self.cfg, prompt_runtime=self.runtime)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local/agent-api/")
        self.addAsyncCleanup(client.aclose)

        async def call(path, body, *, op=None, expected=200):
            now = int(time.time())
            assertion = jwt.encode(dict(sub="1", iat=now, exp=now + 30, aud="xin12306-agent"), secret, algorithm="HS256")
            r = await client.request("PUT" if path.endswith("mandate") else "POST", path, json=body,
                                     headers={"X-Agent-Assertion": assertion, "X-Operation-Id": op or uid()})
            self.assertEqual(r.status_code, expected, r.text)
            return r.json()

        info = await call("trips", dict(title="出行", alias="甲", destination="上海虹桥", date="2031-01-01"))
        route = "trips/" + info["trip_id"] + "/me/"
        query = dict(scope_id=info["scope_id"], text=ACCESS)
        self.model.complete = AsyncMock(side_effect=ModelError("TIMEOUT"))
        await call(route + "interpret", query, expected=503)
        failure_hash = sha256(self.model.complete.await_args.args[0].encode()).hexdigest()
        self.model.complete = AsyncMock(return_value=ModelReply(json.dumps(slot_reply(dict(items=[], unclear=[]), ACCESS))))
        for revision, station in enumerate(["长沙南", "长沙"]):
            op = uid()
            shown = await call(route + "interpret", query, op=op)
            draft = shown["draft_id"]
            self.assertEqual(shown, await call(route + "interpret", query, op=op))
            body = dict(scope_id=info["scope_id"], revision=revision, start=station,
                        feedback=dict(sources={"start": draft}, applied=[], reason="misunderstood"))
            await call(route + "mandate", body)
            with store.transaction() as tx:
                events = list(tx.conn.scalars(sa.select(box.c.payload)))
            saved, = (e for e in events if e.get("target_output_id") == draft)
            output, = (e for e in events if e.get("output_id") == draft)
            self.assertEqual(saved["facts"].get("start_verified", False), revision == 0)
            self.assertTrue(output["facts"]["access_evidence"])
            self.assertEqual(output["facts"]["start_state"], "ABSENT")
            self.assertNotIn("长沙", json.dumps(events, ensure_ascii=False))
            self.assertNotIn("start_proof", json.dumps(events))
        failed, = (e for e in events if e["kind"] == "output.failed")
        self.assertEqual(failed["facts"]["prompt_hash"], failure_hash)
        self.assertEqual(failed["facts"]["generation"], 1)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.model.complete.await_count, 2)
