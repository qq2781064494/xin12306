"""O01/O02 隔离回放，使用真实旅行事务、租约和重规划，绝不接入外部写端点。"""

import asyncio
from copy import deepcopy
import tempfile
import unittest
from unittest.mock import patch

from travel.commands import create, join, membership
from travel.common import Problem, epoch
from travel.execution import CHECK, ReplayExecution, SimulatedTicketing
from travel.negotiation import option
from travel.replanning import change, promote, reconcile
from travel.storage import Store, schema
from travel.worker import Worker


def leg(code, start, end, departure, arrival):
    return dict(ticket_id=code, train=code, start=start, end=end, seat="2", price=7200, stock=3,
                run_date="2031-01-02", departure=f"2031-01-02T{departure}:00+08:00",
                arrival=f"2031-01-02T{arrival}:00+08:00")


class BookingReplay(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = epoch("2031-01-01T10:00:00+08:00")
        self.store = Store("sqlite:///" + folder.name + "/offline.db", clock=lambda: self.now, lease_seconds=8)
        self.addCleanup(self.store.engine.dispose)
        schema.create_all(self.store.engine)
        self.sim = SimulatedTicketing(self.store.clock)
        self.app = ReplayExecution(self.store, self.sim)
        with self.store.transaction() as tx:
            info = create(tx, "A", dict(alias="甲", title="去程", date="2031-01-02", destination="上海虹桥",
                                       latest="13:00", max_gap=30, same_train=False))
            self.tid, self.sid = info["trip_id"], info["scope_id"]
            trip = tx.load(self.tid)
            self.a, self.b = trip["owner"], join(tx, trip, "B", "乙")
            scope = trip["scopes"][self.sid]
            scope["participants"].append(self.b)
            for mid, start in [(self.a, "杭州东"), (self.b, "宁波")]:
                scope["mandates"][mid] = dict(start=start, seat_type="2", share=True, transfer=True,
                    solo_wait=30, accompanied_wait=30, earliest="08:00", latest="13:00", min_transfer=15, budget=20000)
            scope["options"] = {
                self.a: [option(self.a, [leg("G1", "杭州东", "上海虹桥", "10:00", "11:20")])],
                self.b: [option(self.b, [leg("D1", "宁波", "杭州东", "09:00", "10:15"),
                                          leg("G2", "杭州东", "上海虹桥", "10:40", "11:30")])],
            }
            reconcile(tx, trip, scope)
            plan = scope["pending"]
            plan["confirmed"] = list(scope["participants"])
            self.assertTrue(promote(tx, trip, scope, plan, plan["paths"]))
            self.pid = plan["id"]
            tx.save(trip)

    def scope(self):
        with self.store.transaction() as tx:
            return tx.load(self.tid)["scopes"][self.sid]

    def prepare(self, subject="A", request="request"):
        return self.app.prepare(subject, self.sid, self.pid, "sim:" + subject, request)

    async def check(self, seconds=5):
        # 重建 Worker 和执行器，恢复仅凭工作表、操作记录和票务替身的原单状态。
        self.now += seconds
        worker = Worker(self.store, None, None, simulated=True, replay=ReplayExecution(self.store, self.sim))
        for _ in range(4):
            lease = self.store.claim("restart")
            self.assertIsNotNone(lease)
            if lease.kind == CHECK:
                return await worker.process(lease)
            self.assertEqual(lease.kind, "solve")
            await worker.process(lease)
        self.fail("未收到核单工作")

    async def test_o01_ordinary_and_queued_response_loss_never_reissues(self):
        for subject, queued in [("A", False), ("B", True)]:
            self.sim.queued = queued
            op_id = self.prepare(subject)
            old = self.sim.confirm(subject, op_id)
            proof = self.sim.confirm(subject, op_id)
            with self.assertRaises(Problem):
                await self.app.submit(subject, self.sid, op_id, old)
            send = self.sim.send

            async def lost(*args):
                await send(*args)
                raise TimeoutError

            with patch.object(self.sim, "send", lost):
                self.assertEqual(await self.app.submit(subject, self.sid, op_id, proof), "UNKNOWN")
            self.assertEqual(self.prepare(subject), op_id)
            self.assertEqual(await self.app.submit(subject, self.sid, op_id, proof), "UNKNOWN")
            with self.assertRaises(Problem):
                self.prepare(subject, "another")
            with self.assertRaises(Problem):
                self.app.prepare(subject, self.sid, self.pid, "different", "request")
            self.assertNotIn(proof, str(self.scope()))
            self.assertEqual(await self.check(), "QUEUED" if queued else "ACCEPTED")
            op = self.scope()["operations"][op_id]
            self.assertTrue(op["order_ref"])
            if queued:
                self.assertNotEqual(op["order_ref"], op["request_ref"])
                # 退回单笔处理时状态经过 ACCEPTED，不能把队列受理当作出票。
                self.sim.advance(op_id, "ACCEPTED")
                self.assertEqual(await self.check(10), "ACCEPTED")
            self.sim.advance(op_id, "ISSUED")
            self.assertEqual(await self.check(20), "ISSUED")
            self.assertEqual(self.sim.submissions.count(op_id), 1)
        scope = self.scope()
        self.assertEqual([leg["train"] for leg in scope["fixed"][self.b]], ["D1"])
        second = self.prepare("B", "second")
        self.assertEqual(self.scope()["operations"][second]["leg"]["train"], "G2")
        self.assertEqual(set(self.sim.queries), set(self.sim.submissions))

    async def test_o02_permit_first_late_issue_invalidates_competing_draft_exactly_once(self):
        op_id = self.prepare()
        proof = self.sim.confirm("A", op_id)
        send = self.sim.send

        async def after_permit(*args):
            # 外部请求期间允许改约。回放一份先前计算、迟到才可见的竞争草案。
            with self.store.transaction() as tx:
                trip = tx.load(self.tid)
                scope = trip["scopes"][self.sid]
                self.assertEqual(scope["operations"][op_id]["status"], "SUBMITTING")
                alternate = option(self.a, [leg("G9", "杭州东", "上海虹桥", "10:10", "11:27")])
                scope["options"][self.a].append(alternate)
                scope["choices"][self.a] = alternate["id"]
                change(tx, trip, scope, "改约", source="arrival:" + self.a)
                reconcile(tx, trip, scope)
                self.assertIsNone(scope["pending"])
                self.assertIn("核对", scope["reason"])
                earlier = deepcopy(scope)
                earlier["operations"] = {}
                reconcile(tx, trip, earlier)
                scope["pending"] = earlier["pending"]
                self.assertIsNotNone(scope["pending"])
                tx.save(trip)
            return await send(*args)

        with patch.object(self.sim, "send", after_permit):
            self.assertEqual(await self.app.submit("A", self.sid, op_id, proof), "ACCEPTED")
        self.sim.advance(op_id, "ISSUED")
        self.assertEqual(await self.check(), "ISSUED")
        self.assertEqual(await self.app.submit("A", self.sid, op_id, proof), "ISSUED")
        with self.assertRaises(Problem):
            self.prepare(request="again")
        scope = self.scope()
        self.assertEqual([leg["train"] for leg in scope["fixed"][self.a]], ["G1"])
        self.assertIsNone(scope["pending"])
        self.assertEqual(len(scope["history"]), 1)
        self.assertEqual(self.sim.submissions, [op_id])

    async def test_crash_before_send_absence_is_not_failure_and_stale_worker_cannot_settle(self):
        op_id = self.prepare()
        proof = self.sim.confirm("A", op_id)
        with patch.object(self.sim, "send", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.app.submit("A", self.sid, op_id, proof)
        self.assertEqual(self.scope()["operations"][op_id]["status"], "SUBMITTING")
        self.now += 5
        stale = self.store.claim("abandoned")
        self.assertEqual(await self.check(9), "UNKNOWN")
        with self.assertRaises(Problem):
            self.prepare(request="new")
        self.sim.advance(op_id, "FAILED")
        self.assertIsNone(await self.app.process(stale))
        self.assertEqual(self.scope()["operations"][op_id]["status"], "UNKNOWN")
        self.assertEqual(await self.check(10), "FAILED")
        scope = self.scope()
        self.assertEqual(scope["blocked"], [self.a])
        self.assertEqual(scope["impact"]["search"], [self.a])
        self.assertFalse(scope["fixed"])
        self.assertFalse(self.sim.submissions)

    async def test_separate_confirmation_owner_expiry_and_changes_before_permission(self):
        op_id = self.prepare()
        with self.assertRaises(Problem):
            await self.app.submit("A", self.sid, op_id, self.pid)
        with self.assertRaises(Problem):
            self.sim.confirm("B", op_id)
        proof = self.sim.confirm("A", op_id)
        with self.assertRaises(Problem):
            await self.app.submit("B", self.sid, op_id, proof)
        self.now += 61
        with self.assertRaises(Problem):
            await self.app.submit("A", self.sid, op_id, proof)
        proof = self.sim.confirm("A", op_id)
        with self.store.transaction() as tx:
            trip = tx.load(self.tid)
            change(tx, trip, trip["scopes"][self.sid], "先改约")
            tx.save(trip)
        with self.assertRaises(Problem):
            await self.app.submit("A", self.sid, op_id, proof)
        new_id = self.prepare(request="another")
        with self.store.transaction() as tx:
            trip = tx.load(self.tid)
            membership(tx, trip, self.a, "pause")
            tx.save(trip)
        with self.assertRaises(Problem):
            await self.app.submit("A", self.sid, new_id, self.sim.confirm("A", new_id))
        self.assertFalse(self.sim.submissions)

    async def test_cancel_requires_separate_challenge_and_cannot_refund_issued_leg(self):
        self.sim.queued = True
        op_id = self.prepare()
        proof = self.sim.confirm("A", op_id)
        self.assertEqual(await self.app.submit("A", self.sid, op_id, proof), "QUEUED")
        with self.assertRaises(Problem):
            await self.app.cancel("A", self.sid, op_id, proof, "cancel")
        cancel = self.sim.confirm("A", op_id, cancel_id="cancel")
        with self.assertRaises(Problem):
            await self.app.cancel("B", self.sid, op_id, cancel, "cancel")
        for _ in range(2):
            self.assertEqual(await self.app.cancel("A", self.sid, op_id, cancel, "cancel"), "CANCELED")
        self.assertNotIn(self.a, self.scope()["fixed"])

    async def test_changed_fare_cannot_use_prior_consent_or_other_passenger(self):
        with self.assertRaises(Problem):
            self.app.prepare("A", self.sid, self.pid, "sim:B", "wrong-passenger")
        op_id = self.prepare()
        proof = self.sim.confirm("A", op_id)
        before = self.scope()["operations"][op_id]["leg"]
        self.sim.quotes["G1"] = dict(before, price=before["price"] + 1)
        self.assertEqual(await self.app.submit("A", self.sid, op_id, proof), "FAILED")
        self.assertFalse(self.sim.submissions)
        self.assertEqual(self.scope()["impact"]["search"], [self.a])

    async def test_pause_stops_protected_reads_then_resumes_original_operation(self):
        op_id = self.prepare()
        proof = self.sim.confirm("A", op_id)
        await self.app.submit("A", self.sid, op_id, proof)
        with self.store.transaction() as tx:
            trip = tx.load(self.tid)
            membership(tx, trip, self.a, "pause")
            tx.save(trip)
        self.sim.advance(op_id, "ISSUED")
        self.assertEqual(await self.check(), "ACCEPTED")
        self.assertEqual(self.sim.queries, [])
        self.assertTrue(self.scope()["operations"][op_id]["needs_auth"])
        with self.store.transaction() as tx:
            trip = tx.load(self.tid)
            membership(tx, trip, self.a, "resume")
            tx.save(trip)
        # 恢复后用户再次点击。单独提取核单任务，避免本用例发出额外的查询候选请求。
        self.assertEqual(await self.app.submit("A", self.sid, op_id, proof), "ACCEPTED")
        for _ in range(3):
            lease = self.store.claim("restart")
            if lease.kind == CHECK:
                break
        self.assertEqual(await self.app.process(lease), "ISSUED")
        self.assertEqual(self.sim.submissions, [op_id])
        self.assertEqual(self.sim.queries, [op_id])

    async def test_batch_skips_accepted_and_issuance_wins_cancel_race(self):
        self.sim.queued = True
        op_id = self.prepare()
        await self.app.submit("A", self.sid, op_id, self.sim.confirm("A", op_id))
        proof = self.sim.confirm("A", op_id, cancel_id="cancel")
        self.sim.advance(op_id, "ISSUED")
        self.assertEqual(await self.app.cancel("A", self.sid, op_id, proof, "cancel"), "ISSUED")
        with self.assertRaises(Problem):
            await self.app.cancel("A", self.sid, op_id, proof, "cancel-again")
        self.assertEqual(len(self.scope()["fixed"][self.a]), 1)
