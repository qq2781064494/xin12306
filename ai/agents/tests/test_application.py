"""真实 FastAPI、Alembic、SQLite 和 LangGraph 的可控时钟回放，仅替换远程票务。"""

import asyncio
import json
import tempfile
import time
import unittest

import httpx
import jwt
import sqlalchemy as sa

from travel.__main__ import migrate
from travel.access import Vault
from travel.api import create_app
from travel.common import epoch, iso, uid
from travel.mcp_clients import ToolError
from travel.providers import ModelReply
from travel.storage import Store, receipts, trips
from travel.worker import Worker

SECRET = "test-assertion-key-for-api-only-" * 2
DAY = "2031-03-22"
BEIJING, HANGZHOU, JIAXING = "北京南", "杭州东", "嘉兴南"


class Rail:
    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.routes = {BEIJING: [("G1", "06:30", "11:24"), ("G7", "09:00", "13:37")],
                       HANGZHOU: [("G1225", "10:02", "11:09"), ("G1584", "13:07", "14:00")],
                       JIAXING: [("G7572", "10:31", "11:05")], "上海虹桥": [("G7371", "08:10", "09:00")]}
        self.down = False
        self.wait = None

    async def validate_access(self, token, member_id):
        if token != "tmcp_" + member_id * 43:
            raise ToolError("AUTH")
        return iso(self.clock() + 600)

    async def search(self, token, *, date, start, end, seat_type, transfer, train_code=None):
        self.calls.append((start, date, train_code))
        if self.wait:
            started, ready = self.wait
            started.set()
            await ready.wait()
        if self.down:
            raise ToolError("UNAVAILABLE")
        matches = []
        # 模拟可查窗口，仅响应发车日前 14 天内的车次。
        if epoch(date + "T00:00:00+08:00") <= self.clock() + 14 * 86400:
            for train, dep, arr in self.routes[start]:
                if train_code is None or train_code == train:
                    leg = dict(start=start, end=end, departure=f"{date}T{dep}:00+08:00",
                               arrival=f"{date}T{arr}:00+08:00", train=train, price=38000,
                               run_date=date, seat=seat_type, stock=3, ticket_id="private-" + train)
                    matches.append({"legs": [leg]})
        return dict(options=matches, observed_at=iso(self.clock()), coverage="SEARCHED_PAGES_ONLY", truncated=True)


class Application(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = epoch("2031-03-09T10:00:00+08:00")
        self.url = "sqlite:///" + self.folder.name + "/agent.db"
        self.store = Store(self.url, clock=lambda: self.now, lease_seconds=9)
        self.addCleanup(self.store.engine.dispose)
        migrate(self.store)
        migrate(self.store)
        self.rail = Rail(self.store.clock)
        self.vault = Vault("test-only-vault" * 4)
        self.start()

    def start(self, simulated=True):
        self.worker = Worker(self.store, self.rail, self.vault, simulated=simulated)
        app = create_app(self.store, self.rail, self.vault, SECRET, simulated=simulated)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local/agent-api/")
        self.addAsyncCleanup(self.http.aclose)

    async def request(self, who, path, body=None, *, op=None, expected=200, ttl=45):
        now = int(time.time())
        token = jwt.encode(dict(sub=who, aud="xin12306-agent", iat=now, exp=now + ttl), SECRET, algorithm="HS256")
        headers = {"X-Agent-Assertion": token, "X-Operation-Id": op or uid()}
        method = "GET" if body is None else "PUT" if path.endswith(("/mandate", "/access")) else "POST"
        reply = await self.http.request(method, path, headers=headers, json=body)
        self.assertEqual(reply.status_code, expected, (path, reply.text))
        self.assertEqual(reply.headers.get("cache-control"), "no-store")
        return reply.json()

    async def create(self, count=2):
        request = dict(title="春游", destination="上海虹桥", latest="14:00", alias="甲", date=DAY)
        op = uid()
        info = await self.request("1", "trips", request, op=op)
        self.assertEqual(info, await self.request("1", "trips", request, op=op))
        await self.request("1", "trips", dict(request, alias="另一人"), op=op, expected=409)
        self.tid, self.sid = info["trip_id"], info["scope_id"]
        self.path = "trips/" + self.tid
        for who in range(2, count + 1):
            invite = await self.request("1", self.path + "/invitations", {})
            link = "invitations/" + invite["invitation_id"] + "/accept"
            await self.request(str(who), link, {"alias": "成员" + str(who)})
            await self.request("9", link, {"alias": "重复"}, expected=409)

    async def mandate(self, who, **changes):
        body = dict(scope_id=self.sid, start={"1": BEIJING, "2": HANGZHOU, "3": JIAXING}[who],
                    share=True, budget=49999, revision=0)
        return await self.request(who, self.path + "/me/mandate", body | changes)

    async def drain(self):
        for _ in range(40):
            if not await self.worker.once():
                return
        self.fail("发生无界自动协商")

    async def scope(self, who="1"):
        return (await self.request(who, self.path))["scopes"][0]

    async def mine(self, who):
        return await self.request(who, self.path + "/me")

    async def decide(self, who, plan, expected=200):
        return await self.request(who, "proposals/" + plan["id"] + "/decisions",
                                  dict(digest=plan["digest"], decision="CONFIRM"), expected=expected)

    async def test_zero_budget_survives_api_and_excludes_all_paid_candidates(self):
        await self.create()
        await self.mandate("1", budget=0)
        await self.mandate("2")
        await self.drain()
        own = await self.mine("1")
        self.assertEqual(own["scopes"][0]["mandate"]["budget"], 0)
        self.assertEqual(own["scopes"][0]["options"], [])
        self.assertEqual(own["scopes"][0]["operations"], [])
        self.assertIsNone((await self.scope())["pending"])
        # 负数仍拒绝且不能覆盖已保存的零上限；此测试没有提供免票库存。
        await self.request("1", self.path + "/me/mandate",
            dict(scope_id=self.sid, revision=1, start=BEIJING, budget=-1), expected=422)
        self.assertEqual((await self.mine("1"))["scopes"][0]["mandate"]["budget"], 0)

    async def test_concurrent_joint_replan_and_fenced_final_confirmation(self):
        await self.create()
        await asyncio.gather(self.mandate("1"), self.mandate("2"))
        await self.drain()
        p = (await self.scope())["pending"]
        self.assertEqual(p["gap"], 15)
        await asyncio.gather(self.decide("1", p), self.decide("2", p), self.decide("1", p))
        self.assertCountEqual((await self.scope())["pending"]["confirmed"], p["changed"])
        await self.drain()
        original = (await self.scope())["active"]
        self.assertEqual(original["id"], p["id"])
        # 两个独立会员并发提案，任何顺序都必须保留两个选择。
        async def offer(who):
            choice = (await self.mine(who))["scopes"][0]["options"][1]
            await self.request(who, "scopes/" + self.sid + "/proposals",
                               dict(option_id=choice["id"], base_version=p["version"]))
        await asyncio.gather(offer("1"), offer("2"))
        await self.drain()
        scope = await self.scope()
        self.assertEqual(scope["active"], original)
        self.assertEqual(scope["pending"]["gap"], 23)
        new = scope["pending"]
        await asyncio.gather(self.decide("1", new), self.decide("2", new))
        # 最后一票后复核期间暂停，晚到结果不能切换共同版本。
        self.rail.wait = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(self.worker.once())
        await asyncio.wait_for(self.rail.wait[0].wait(), timeout=3)
        await self.request("1", self.path + "/me/pause", {})
        self.rail.wait[1].set()
        await task
        self.assertEqual((await self.scope())["active"], original)
        await self.decide("2", new, expected=409)

    async def test_l01_lease_takeover_and_l04_new_input_while_querying(self):
        await self.create()
        await self.mandate("1")
        while True:
            first = self.store.claim("old")
            if first.kind == "search":
                break
            await self.worker.process(first)
        snap, now = self.worker.read(first)
        result = await self.worker.external(first, snap, now)
        self.now += 10
        restarted = Store(self.url, clock=self.store.clock, lease_seconds=9)
        self.addCleanup(restarted.engine.dispose)
        self.worker = Worker(restarted, self.rail, self.vault, simulated=True)
        while True:
            new = restarted.claim("new")
            if new.kind == "search":
                break
            await self.worker.process(new)
        self.assertEqual(first.id, new.id)
        self.assertGreater(new.epoch, first.epoch)
        self.assertFalse(self.worker.finish(first, snap, result))
        self.rail.wait = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(self.worker.process(new))
        await asyncio.wait_for(self.rail.wait[0].wait(), 3)
        await self.mandate("1", latest="12:00", revision=1)
        self.rail.wait[1].set()
        self.assertFalse(await task)
        await self.drain()
        mine = (await self.mine("1"))["scopes"][0]
        self.assertEqual([p["legs"][0]["train"] for p in mine["options"]], ["G1"])
        self.assertEqual(len(self.rail.calls), 3)

    async def test_l03_member_grants_privacy_expiry_and_retry(self):
        self.start(simulated=False)
        await self.create()
        await self.request("1", self.path, ttl=-1, expected=401)
        await self.request("3", self.path, expected=404)
        await self.request("1", self.path + "/me/access", {"access_token": "tmcp_" + "2" * 43}, expected=403)
        await self.request("2", self.path + "/me/access", {"access_token": "SECRET"}, expected=422)
        await self.mandate("1", access_token="tmcp_" + "1" * 43)
        await self.mandate("2")
        await self.drain()
        self.assertIn("授权", (await self.mine("2"))["scopes"][0]["todo"])
        await self.request("2", self.path + "/me/access", {"access_token": "tmcp_" + "2" * 43})
        await self.drain()
        scope = await self.scope()
        self.assertNotIn("49999", str(scope))
        self.assertNotIn("ticket_id", str(scope))
        self.assertNotIn("grant", str(await self.mine("1")))
        option = (await self.mine("1"))["scopes"][0]["options"][0]
        await self.request("2", "scopes/" + self.sid + "/proposals",
                           dict(base_version=0, option_id=option["id"]), expected=404)
        with self.store.transaction() as tx:
            state = tx.conn.scalar(sa.select(trips.c.state))
            # 测试替身不应把授权令牌拼入任何可观察的业务响应。
            self.assertNotIn("tmcp_", str(state))
            self.assertNotIn("tmcp_", str(tx.conn.execute(sa.select(receipts)).all()))
        self.now += 901
        await self.drain()
        self.assertFalse((await self.mine("1"))["has_access"])
        self.assertIsNone((await self.scope())["pending"])
        await self.decide("1", scope["pending"], expected=409)

    async def test_l02_timed_reply_early_and_expired(self):
        self.rail.routes[HANGZHOU] = [("G7572", "09:58", "11:05")]
        await self.create(3)
        await self.mandate("1")
        await self.mandate("2", solo_wait=15)
        await self.mandate("3")
        await self.drain()
        c = (await self.mine("3"))["commitments"][0]
        self.assertEqual((await self.mine("1"))["commitments"], [])
        route = "commitments/" + c["id"] + "/responses"
        await self.request("1", route, {"accept": True}, expected=404)
        self.now += 1200
        await self.request("3", route, {"accept": True})
        await self.drain()
        self.now += 600
        await self.drain()
        self.assertEqual((await self.mine("3"))["commitments"][0]["status"], "ACCEPTED")
        pending = (await self.scope())["pending"]
        self.assertEqual(pending["gap"], 19)
        await self.request("3", "commitments/" + c["id"] + "/withdraw", {})
        await self.drain()
        await self.decide("2", pending, expected=409)
        self.assertIsNone((await self.scope())["pending"])

    async def test_exact_deadline_never_restores_a_commitment(self):
        self.rail.routes[HANGZHOU] = [("G7572", "09:58", "11:05")]
        await self.create(3)
        await self.mandate("1")
        await self.mandate("2", solo_wait=15)
        await self.mandate("3")
        await self.drain()
        c = (await self.mine("3"))["commitments"][0]
        self.now = epoch(c["expires_at"])
        await self.request("3", "commitments/" + c["id"] + "/responses", {"accept": True}, expected=409)
        await self.drain()
        self.assertEqual((await self.mine("3"))["commitments"][0]["status"], "EXPIRED")
        self.assertIsNone((await self.scope())["pending"])

    async def test_targeted_counter_uses_a_real_option_but_is_not_a_vote(self):
        await self.create()
        await self.mandate("1")
        await self.mandate("2")
        await self.drain()
        first = (await self.scope())["pending"]
        for user in "12":
            await self.decide(user, first)
        await self.drain()
        choice = (await self.mine("1"))["scopes"][0]["options"][1]
        await self.request("1", "scopes/" + self.sid + "/proposals",
                           dict(option_id=choice["id"], base_version=first["version"]))
        await self.drain()
        plan = (await self.scope())["pending"]
        self.assertEqual(plan["confirmed"], [])
        self.assertEqual(plan["gap"], 23)
        self.assertIn("G1584", str((await self.request("1", self.path + "/events"))["events"]))
        with self.store.transaction() as tx:
            scope = tx.load(self.tid)["scopes"][self.sid]
            responses = [m for m in scope["messages"] if m["action"] == "COUNTER"]
            self.assertEqual([stamp[11:16] for stamp in responses[0]["window"]], ["13:07", "14:00"])
            self.assertEqual(responses[0]["revision"], scope["revision"])
            self.assertEqual(responses[0]["source"], "AGENT")
            self.assertIsNone(responses[0]["decision_key"])

    async def test_exit_invalidates_only_the_remaining_members_meeting_check(self):
        await self.create(3)
        for who in "123":
            await self.mandate(who)
        await self.drain()
        old = (await self.scope())["pending"]
        for who in "123":
            await self.decide(who, old)
        await self.drain()
        baseline = len(self.rail.calls)
        await self.request("3", self.path + "/me/leave", {})
        await self.drain()
        with self.store.transaction() as tx:
            scope = tx.load(self.tid)["scopes"][self.sid]
        self.assertEqual(len(scope["participants"]), 2)
        self.assertCountEqual(scope["impact"]["recheck"], scope["participants"])
        self.assertCountEqual(scope["impact"]["confirm"], scope["participants"])
        self.assertEqual(len(self.rail.calls), baseline)

    async def test_decline_fences_old_solve_and_identical_background_rediscovery(self):
        # 只剩一个可行组合；他人刷新或旧工作迟到不能把本人刚拒绝的正文重新送签。
        self.rail.routes[BEIJING] = self.rail.routes[BEIJING][:1]
        self.rail.routes[HANGZHOU] = self.rail.routes[HANGZHOU][:1]
        await self.create()
        for who in "12":
            await self.mandate(who)
        await self.drain()
        plan = (await self.scope())["pending"]
        await self.decide("1", plan)
        with self.store.transaction() as tx:
            trip = tx.load(self.tid)
            tx.schedule(trip, trip["scopes"][self.sid], "solve")
        old = self.store.claim("delayed-solver")
        self.assertEqual(old.kind, "solve")
        snapshot, now = self.worker.read(old)
        result = await self.worker.external(old, snapshot, now)
        await self.request("2", "proposals/" + plan["id"] + "/decisions",
                           dict(digest=plan["digest"], decision="DECLINE"))
        self.assertFalse(self.worker.finish(old, snapshot, result))
        endpoint = "scopes/" + self.sid + "/proposals"
        await self.request("1", endpoint, dict(base_version=0, refresh=True))
        await self.drain()
        self.assertIsNone((await self.scope())["pending"])
        await self.decide("1", plan, expected=409)
        # 拒绝者本人可以在查看候选后主动重提；已过期的签字不能继承。
        selected = (await self.mine("2"))["scopes"][0]["options"][0]
        await self.request("2", endpoint, dict(base_version=0, option_id=selected["id"]))
        await self.drain()
        replacement = (await self.scope())["pending"]
        self.assertNotEqual(plan["id"], replacement["id"])
        self.assertEqual(plan["digest"], replacement["digest"])
        self.assertEqual(replacement["confirmed"], [])

    async def test_commitment_evidence_is_private_and_revision_bound(self):
        # 只按本人视图回应首轮提议；注入用于测试来源绑定和投影，不是实测模型。
        class Agent:
            provider, model = "injected", "fixture"

            async def complete(self, system, payload, schema):
                timing = payload.get("timing", {}).get("T1", {})
                needed = timing.get("company") == "UNCONFIRMED"
                answer = dict(action="ASK_COMMITMENT" if needed else "PROPOSE",
                    option="T1", wait_minutes=timing.get("personal_wait_minutes"),
                    basis="COMPANY" if needed else "PREFERENCE")
                if "recipient" in schema["properties"]:
                    answer["recipient"] = timing["available_peers"][0] if needed else ""
                return ModelReply(json.dumps(answer))

        self.worker = Worker(self.store, self.rail, self.vault, simulated=True, model=Agent())
        self.rail.routes[HANGZHOU] = [("G7572", "09:58", "11:05")]
        await self.create(3)
        for who in "123":
            await self.mandate(who, solo_wait=15 if who == "2" else 30)
        await self.drain()
        mine, provider = await self.mine("2"), await self.mine("3")
        details = mine["scopes"][0]["decision"]["assessment"]
        self.assertEqual((details["gap"], details["wait"], details["solo_over"]), (19, 19, 4))
        item = provider["commitments"][0]
        self.assertEqual(item["source"], "MODEL")
        self.assertNotIn("decision_key", item)
        self.assertNotIn("option", item)
        self.assertNotIn("solo_over", str(await self.scope()))
        self.assertNotIn("available_providers", str(mine))
        self.assertFalse((await self.mine("1"))["commitments"])
        await self.request("3", "commitments/" + item["id"] + "/responses", {"accept": True})
        self.assertIsNone((await self.mine("2"))["scopes"][0]["decision"])
        await self.drain()
        self.assertEqual((await self.mine("2"))["scopes"][0]["decision"]["assessment"]["company"], "ACCEPTED")

    async def test_expiry_during_final_check_keeps_plan_unpublished(self):
        self.start(simulated=False)
        await self.create()
        for who in "12":
            await self.mandate(who, access_token="tmcp_" + who * 43)
        await self.drain()
        plan = (await self.scope())["pending"]
        for who in "12":
            await self.decide(who, plan)
        self.rail.wait = asyncio.Event(), asyncio.Event()
        self.now += 599
        task = asyncio.create_task(self.worker.once())
        await asyncio.wait_for(self.rail.wait[0].wait(), 3)
        self.now += 1
        self.rail.wait[1].set()
        await task
        self.assertIsNone((await self.scope())["active"])
        self.assertIn("重新授权", (await self.mine("1"))["scopes"][0]["todo"])

    async def test_final_check_timeout_rechecks_same_signed_plan(self):
        await self.create()
        for who in "12":
            await self.mandate(who)
        await self.drain()
        plan = (await self.scope())["pending"]
        for who in "12":
            await self.decide(who, plan)
        self.rail.down = True
        await self.drain()
        self.assertIsNone((await self.scope())["active"])
        self.assertEqual(len((await self.scope())["pending"]["confirmed"]), 2)
        self.rail.down = False
        self.now += 5
        await self.drain()
        self.assertEqual((await self.scope())["active"]["id"], plan["id"])

    async def test_waiting_25_days_and_independent_return(self):
        self.now = epoch("2031-03-01T10:00:00+08:00")
        await self.create(3)
        group = (await self.scope())["participants"]
        back = await self.request("1", self.path + "/scopes", dict(title="返程", date="2031-03-26",
                         destination="杭州东", participants=group[1:], same_train=True))
        for who in "123":
            await self.mandate(who)
        for who in "23":
            await self.mandate(who, scope_id=back["scope_id"], start="上海虹桥")
        await self.drain()
        self.assertIsNone((await self.scope())["pending"])
        self.now += 7 * 86400
        await self.drain()
        outbound = (await self.scope())["pending"]
        await asyncio.gather(*(self.decide(who, outbound) for who in "123"))
        await self.drain()
        self.assertIsNotNone((await self.scope())["active"])
        self.now += 4 * 86400
        await self.drain()
        self.assertEqual(len((await self.mine("1"))["scopes"]), 1)
        ret = (await self.request("2", self.path))["scopes"][1]
        self.assertEqual(ret["pending"]["gap"], 0)
        await asyncio.gather(*(self.decide(who, ret["pending"]) for who in "23"))
        await self.drain()
        self.now += 10 * 86400
        for who in "123":
            await self.request(who, "scopes/" + self.sid + "/complete", {})
        self.now += 4 * 86400
        await self.drain()
        for who in "23":
            await self.request(who, "scopes/" + back["scope_id"] + "/complete", {})
        self.assertEqual((await self.request("2", self.path))["status"], "COMPLETED")
        history = await self.request("1", self.path + "/events")
        self.assertNotIn("返程", str(history))
        self.assertEqual((await self.request("1", self.path + "/events?after=" + str(history["cursor"])))["events"], [])

    async def test_rail_outage_retries_do_not_fabricate_a_sale_or_empty_trip(self):
        await self.create()
        await self.mandate("1")
        self.rail.down = True
        await self.drain()
        self.assertIn("暂不可查", (await self.mine("1"))["scopes"][0]["todo"])
        self.rail.down = False
        self.now += 5
        await self.drain()
        self.assertEqual(len((await self.mine("1"))["scopes"][0]["options"]), 2)
        self.assertEqual(len(self.rail.calls), 2)
