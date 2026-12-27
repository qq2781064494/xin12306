"""正式 Agent 执行器与 API：只替换票务连接器，模拟回执丢失、授权与版本竞争。"""

import asyncio
import secrets
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import jwt

from benchmark.runtime import _Replay, _subject
from travel.api import create_app
from travel.booking import BookingExecution
from travel.common import iso, uid
from travel.mcp_clients import ToolError
from travel.worker import Worker


class ProjectRail(_Replay):
    async def search(self, token, **kwargs):
        result = await super().search(token, **kwargs)
        for p in result["options"]:
            for leg in p["legs"]:
                leg.update(offer_ref="offer-" + leg["train"], capacity_ref="anonymous")
        return result

    async def quote(self, token, leg):
        return dict(quote_ref="quote", quote_until=iso(self.now + 60))

    async def capacity(self, token, refs):
        self.demands = refs
        return self.capacity_result

    async def authorize(self, token, subject, op, read_only):
        if self.tokens[token][0] != chr(int(subject)):
            raise ToolError("AUTH")
        self.read_only = read_only
        return iso(self.now + 300)

    async def passengers(self, token):
        return [{"passenger_ref": "opaque", "label": "甲**"}]

    async def prepare(self, token, op, passenger_ref=None):
        leg = op["leg"]
        state = self.statuses.setdefault(op["id"], dict(operationId=op["id"], operationType=op["type"],
            businessState="AWAITING_CONFIRMATION", version=1, slotId=op["slot_id"], intentId=uid(),
            intentRef="intent", expiresAt=iso(self.now + 180), orderTerminal=False, operationTerminal=False,
            cancelEligible=False, safeToRebook=False, trainCode=leg["train"], seatType=leg["seat"],
            quantity=1, unitPriceCents=leg["price"], totalCents=leg["price"], start=leg["start"], end=leg["end"],
            arrivalDateTime=leg["arrival"], departureDateTime=leg["departure"], runDate=leg["run_date"]))
        return dict(state)

    async def submit(self, token, op, proof, version):
        self.sent.append(op["id"])
        state = self.statuses[op["id"]]
        if op["type"] == "CANCEL":
            state.update(version=3, businessState="CANCELED", operationTerminal=True)
            self.statuses[op["original_id"]].update(businessState="CANCELED", version=4,
                orderTerminal=True, operationTerminal=True, safeToRebook=True, cancelEligible=False)
        else:
            state.update(version=3, businessState="WAITING", cancelEligible=True)
        if self.lost:
            raise ToolError("UNAVAILABLE")
        return dict(state)

    async def status(self, token, oid):
        self.looked_up.append(oid)
        return dict(self.statuses[oid])


class ControlledBooking(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = dict(auth=True, routes=[["A","北京南","G1","06:30","11:24"],
                                      ["B","杭州东","G1225","10:02","11:09"]])
        rail = self.rail = ProjectRail(directory.name, data)
        self.addCleanup(rail.store.engine.dispose)
        rail.seed(data)
        rail.capacity_result = "FEASIBLE_AT_CHECK"
        rail.statuses, rail.sent, rail.looked_up, rail.lost = {}, [], [], False
        self.executor = BookingExecution(rail.store, rail, rail.vault, enabled=True)
        rail.worker = Worker(rail.store, rail, rail.vault, booking=self.executor)
        rail.app = create_app(rail.store, rail, rail.vault, rail.secret, booking=self.executor)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=rail.app), base_url="http://test/agent-api/")
        self.addAsyncCleanup(self.http.aclose)
        for actor in "AB":
            await rail.request(actor, "access", actor, {"ttl": 3600})
        await rail.step(["solve"])
        await rail.step(["run"])
        await rail.step(["sign", "A", "B"])

    def scope(self):
        with self.rail.store.transaction() as tx:
            return tx.load(self.rail.tid)["scopes"][self.rail.sid]

    async def request(self, path, body=None, *, actor="A", expected=200, key=None):
        now = int(time.time())
        proof = jwt.encode(dict(sub=_subject(actor), iat=now, exp=now+30, aud="xin12306-agent"),
                           self.rail.secret, algorithm="HS256")
        method = "GET" if body is None else ("PUT" if path.endswith("/access") else "POST")
        response = await self.http.request(method, path, json=body, headers={
            "X-Agent-Assertion": proof, "X-Operation-Id": key or uid()})
        self.assertEqual(response.status_code, expected, response.text)
        self.assertNotIn("tmcp_", response.text)
        self.assertNotIn("bcf_", response.text)
        return response.json()

    async def initialize(self):
        await self.rail.step(["run"])
        scope = self.scope()
        self.assertEqual(self.rail.demands, ["anonymous", "anonymous"])
        self.assertEqual(scope["verification"]["capacity"], "FEASIBLE_AT_CHECK")
        path = f"scopes/{self.rail.sid}/booking-intents"
        request = dict(plan_id=scope["active"]["id"], slot=0)
        left, right = await asyncio.gather(self.request(path, request), self.request(path, request))
        self.assertEqual(left["id"], right["id"])
        return "booking-intents/" + left["id"]

    async def access(self, path, **kwargs):
        value = "tmcp_" + secrets.token_urlsafe(32)
        self.rail.tokens[value] = ("A", self.rail.now + 300)
        return await self.request(path + "/access", {"access_token": value}, **kwargs)

    async def prepare(self, path, cancel=False):
        await self.access(path)
        body = {} if cancel else {"passenger_ref": "opaque"}
        op = await self.request(path + "/prepare", body)
        self.assertEqual(op["status"], "PREPARED")

    async def confirm(self, path, **kwargs):
        token = "bcf_" + secrets.token_urlsafe(32)
        return await self.request(path + "/confirm", dict(confirmation_ref=token, version=2), **kwargs)

    async def test_loss_must_only_poll_original_then_preserve_fixed_prefix(self):
        path = await self.initialize()
        await self.prepare(path)
        self.rail.lost = True
        first, second = await asyncio.gather(self.confirm(path), self.confirm(path))
        self.assertTrue({first["status"], second["status"]} <= {"UNKNOWN", "SUBMITTING"})
        self.assertEqual(self.rail.sent, [first["id"]])
        self.rail.statuses[first["id"]].update(version=6, businessState="ISSUED", orderTerminal=True,
                                                operationTerminal=True, cancelEligible=False)
        self.rail.now += 6
        self.rail.worker = Worker(self.rail.store, self.rail, self.rail.vault, booking=self.executor)
        await self.rail.step(["run"])
        self.assertEqual((await self.request(path))["status"], "ISSUED")
        self.assertEqual(len(self.scope()["fixed"][self.rail.ids["A"]]), 1)
        self.assertEqual(self.rail.looked_up, [first["id"]])
        await self.request(path, actor="B", expected=404)
        share = await self.request(f"trips/{self.rail.tid}", actor="B")
        self.assertNotIn(first["id"], str(share))
        self.assertNotIn("offer_ref", str(share))

    async def test_withdraw_before_submit_denies_permission(self):
        path = await self.initialize()
        await self.prepare(path)
        await self.rail.request("B", "pause", "pause")
        await self.confirm(path, expected=409)
        self.assertFalse(self.rail.sent)

    async def test_stock_changed_between_challenge_and_permission(self):
        path = await self.initialize()
        await self.prepare(path)
        self.rail.capacity_result = "INFEASIBLE"
        await self.confirm(path, expected=409)
        self.assertFalse(self.rail.sent)
        self.assertEqual((await self.request(path))["status"], "PREPARED")

    async def test_recovery_before_prepare_does_not_issue_a_new_operation(self):
        path = await self.initialize()
        await self.access(path)
        with patch.object(self.rail, "prepare", AsyncMock(side_effect=ToolError("BEFORE_WRITE"))):
            op = await self.request(path + "/prepare", {"passenger_ref": "opaque"})
            self.assertEqual(op["status"], "NEEDS_ACCESS")
        await self.prepare(path)
        self.assertEqual(len(self.scope()["operations"]), 1)
        self.assertEqual(self.rail.sent, [])

    async def test_missing_after_submit_never_reopens_preparation_or_creates_a_new_purchase(self):
        path = await self.initialize()
        await self.prepare(path)
        self.rail.lost = True
        submitted = await self.confirm(path)
        self.assertEqual(submitted["status"], "UNKNOWN")
        with patch.object(self.rail, "status", AsyncMock(side_effect=ToolError("NOT_FOUND"))):
            await self.request(path + "/reconcile", {})
            await self.rail.step(["run"])
        current = await self.request(path)
        self.assertEqual((current["id"], current["status"]), (submitted["id"], "UNKNOWN"))
        # 此错误类别只允许未提交的准备阶段同号重试；提交之后连准备接口也不能放出新许可。
        with patch.object(self.rail, "prepare", AsyncMock(side_effect=AssertionError("不可重新准备"))):
            repeated = await self.request(path + "/prepare", {"passenger_ref": "opaque"})
        self.assertEqual(repeated["id"], submitted["id"])
        self.assertEqual(self.rail.sent, [submitted["id"]])
        self.assertEqual(len(self.scope()["operations"]), 1)

    async def test_confirmation_observed_before_browser_response_and_leave(self):
        path = await self.initialize()
        await self.prepare(path)
        oid = path.split("/")[-1]
        self.rail.statuses[oid].update(version=2, businessState="CONFIRMED")
        await self.request(path + "/reconcile", {})
        await self.rail.step(["run"])
        self.assertEqual((await self.request(path))["version"], 2)
        await self.confirm(path)
        await self.request(f"trips/{self.rail.tid}/me/leave", {}, expected=409)
        await self.request(f"trips/{self.rail.tid}/me/pause", {})
        self.assertTrue((await self.request(path))["needs_access"])

    async def test_replan_closes_local_unsubmitted_intent(self):
        path = await self.initialize()
        await self.access(path)
        await self.rail.request("B", "pause", "pause")
        self.assertEqual((await self.request(path))["status"], "EXPIRED")
        self.assertFalse(self.rail.sent)

    async def test_cancel_needs_a_new_operation_and_original_order_readback(self):
        path = await self.initialize()
        await self.prepare(path)
        purchase = await self.confirm(path)
        self.assertTrue(purchase["cancel_eligible"])
        cancel = await self.request(path + "/cancel-queue", {})
        self.assertNotEqual(purchase["id"], cancel["id"])
        self.assertEqual(len(self.rail.sent), 1)
        other = "booking-intents/" + cancel["id"]
        await self.prepare(other, cancel=True)
        await self.confirm(other)
        self.assertEqual((await self.request(path))["status"], "QUEUED")
        await self.rail.step(["run"])
        self.assertEqual((await self.request(path))["status"], "CANCELED")
        self.assertEqual(self.rail.sent, [purchase["id"], cancel["id"]])

    async def test_combination_limit_prevents_publishing_individually_valid_offers(self):
        self.rail.capacity_result = "INFEASIBLE"
        await self.rail.step(["run"])
        self.assertIsNone(self.scope()["active"])
        self.assertIsNone(self.scope()["pending"])
        self.assertTrue(self.scope()["blocked"])

    async def test_renew_inflight_and_disable_new_booking_preserves_readback(self):
        path = await self.initialize()
        await self.prepare(path)
        op = await self.confirm(path)
        self.rail.now += 301
        await self.rail.step(["run"])
        self.assertTrue((await self.request(path))["needs_access"])
        self.executor.enabled = False
        await self.access(path)
        self.assertTrue(self.rail.read_only)
        await self.rail.step(["run"])
        self.assertEqual(self.rail.looked_up, [op["id"]])
        self.assertEqual(len(self.rail.sent), 1)
