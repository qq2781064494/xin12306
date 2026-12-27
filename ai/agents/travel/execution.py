"""只供 SQLite 隔离回放使用的 P4 执行器。生产入口没有购票、取消或签发确认的能力。"""

from .commands import member
from .common import Problem, digest, epoch, require, uid
from .negotiation import terms
from .booking_state import CHECK, IN_FLIGHT, finalize, next_leg

TERMINAL = {"ISSUED", "FAILED", "CANCELED"}


class SimulatedTicketing:
    """模拟另一进程持有的票务事实。重启执行器不重置该替身的操作号或订单。"""

    def __init__(self, clock, *, queued=False):
        self.clock, self.queued = clock, queued
        self.intents, self.confirmations = {}, {}
        self.quotes = {}
        self.submissions, self.queries = [], []

    def _available(self, leg):
        # 初始模拟报价来自测试矩阵。回放可在确认后替换某段库存或票价。
        live = self.quotes.get(leg["ticket_id"], leg)
        return live["stock"] > 0 and live["price"] > 0 and terms(live) == terms(leg)

    def prepare(self, subject, op, passenger):
        # 测试乘车人引用按主体固定，不接收真实身份材料。一次准备没有占座副作用。
        require(passenger == "sim:" + subject, "模拟乘车人不属于本人", 403)
        require(op["id"] in self.intents or self._available(op["leg"]), "模拟报价已变更", 409)
        intent = self.intents.setdefault(op["id"], dict(
            subject=subject, digest=op["digest"], until=op["until"], intent_id=uid(),
            status="PREPARED", version=0))
        require(intent["digest"] == op["digest"], "同号不同内容", 409)
        return intent["intent_id"]

    def confirm(self, subject, op_id, *, cancel_id=None):
        """模拟本人在票务侧完成挑战。刷新凭据仅覆盖对应意图和用途，不改变操作号。"""
        intent = self.intents[op_id]
        require(subject == intent["subject"], "非本人挑战", 403)
        require(intent["status"] == ("QUEUED" if cancel_id else "PREPARED"), "当前状态不可确认", 409)
        until = self.clock() + 60
        if not cancel_id:
            until = min(until, intent["until"])
        proof = uid()
        self.confirmations[op_id, cancel_id] = (subject, intent["digest"], proof, until)
        return proof

    def validate(self, op_id, subject, fingerprint, proof, cancel_id=None):
        grant = self.confirmations.get((op_id, cancel_id))
        require(grant and grant[:3] == (subject, fingerprint, proof) and self.clock() < grant[3],
                "缺少有效的本人操作确认", 403)

    def advance(self, op_id, status):
        """注入权威回读结果；FAILED 代表已确定关闭，旧请求此后也不得迟到受理。"""
        intent = self.intents[op_id]
        require(intent["status"] not in TERMINAL and status in TERMINAL | {"ACCEPTED"}, "非法票务状态", 409)
        require(intent["status"] != "PREPARED" or status == "FAILED", "尚未受理", 409)
        intent.update(status=status, version=intent["version"] + 1)

    async def send(self, op, subject, proof, cancel_id):
        op_id = op["id"]
        intent = self.intents[op_id]
        self.validate(op_id, subject, op["digest"], proof, cancel_id)
        if cancel_id:
            if intent["status"] == "QUEUED":
                self.advance(op_id, "CANCELED")
        elif intent["status"] == "PREPARED":
            if not self._available(op["leg"]):
                self.advance(op_id, "FAILED")
                return dict(intent)
            self.submissions.append(op_id)
            intent.update(status="QUEUED" if self.queued else "ACCEPTED", version=1, order_ref=uid())
            if self.queued:
                intent["request_ref"] = uid()
        return dict(intent)

    async def status(self, op_id, subject):
        self.queries.append(op_id)
        intent = self.intents.get(op_id)
        require(not intent or intent["subject"] == subject, "禁止跨会员核单", 403)
        # 许可领取后尚未发出或还未查到，均不能证明这笔请求不会迟到。
        return dict(intent) if intent and intent["status"] != "PREPARED" else None


class ReplayExecution:
    """模拟写入仅可显式注入本地回放。任务队列只负责核对，永远不重发购买。"""

    def __init__(self, store, simulator):
        require(store.sqlite and type(simulator) is SimulatedTicketing, "只允许离线模拟", 403)
        self.store, self.simulator = store, simulator

    def prepare(self, subject, scope_id, plan_id, passenger, request_id):
        def reserve(tx):
            trip = tx.load(scope_id)
            scope, mid = trip["scopes"][scope_id], member(trip, subject)
            slot, leg = next_leg(trip, scope, mid, plan_id, tx.now)
            revision = [scope["revision"], trip["members"][mid]["revision"]]
            for old in scope["operations"].values():
                if old["member_id"] != mid:
                    continue
                require(old["status"] not in IN_FLIGHT, "请先核对原操作", 409)
                if old["status"] in {"PREPARING", "PREPARED"}:
                    require(old["until"] <= tx.now or old["revision"] != revision or old["plan"] != plan_id,
                            "此段已有待确认意图", 409)
                    old["status"] = "EXPIRED"
            op_id = uid()
            scope["operations"][op_id] = dict(
                id=op_id, member_id=mid, plan=plan_id, slot=slot, leg=leg, status="PREPARING",
                digest=digest([op_id, subject, passenger, plan_id, slot, terms(leg)]),
                until=min(tx.now + 180, epoch(leg["departure"])), revision=revision, version=0)
            tx.save(trip)
            return op_id

        # 先提交客户端收据和稳定操作号，重试准备时不重建意图。
        op_id = self.store.command(subject, request_id, ["book", scope_id, plan_id, passenger], reserve)
        with self.store.transaction() as tx:
            op = tx.load(scope_id)["scopes"][scope_id]["operations"][op_id]
        if op["status"] == "PREPARING":
            try:
                intent_id = self.simulator.prepare(subject, op, passenger)
            except Problem:
                # 仅票务明确拒绝准备时直接释放；网络中断仍保留原号供重试。
                with self.store.transaction() as tx:
                    trip = tx.load(scope_id)
                    old = trip["scopes"][scope_id]["operations"][op_id]
                    if old["status"] == "PREPARING":
                        old["status"] = "EXPIRED"
                        tx.save(trip)
                raise
            with self.store.transaction() as tx:
                trip = tx.load(scope_id)
                op = trip["scopes"][scope_id]["operations"][op_id]
                if op["status"] == "PREPARING":
                    op.update(status="PREPARED", intent_id=intent_id)
                    tx.save(trip)
        return op_id

    async def submit(self, subject, scope_id, op_id, proof):
        return await self._send(subject, scope_id, op_id, proof, None)

    async def cancel(self, subject, scope_id, op_id, proof, cancel_id):
        require(cancel_id and cancel_id != op_id, "取消需要独立操作号", 409)
        return await self._send(subject, scope_id, op_id, proof, cancel_id)

    async def _send(self, subject, scope_id, op_id, proof, cancel_id):
        with self.store.transaction() as tx:
            trip = tx.load(scope_id)
            mid, scope = member(trip, subject), trip["scopes"][scope_id]
            op = scope["operations"].get(op_id)
            require(op and op["member_id"] == mid)
            person = trip["members"][mid]
            require(person["status"] == "ACTIVE", "本人已暂停", 403)
            if cancel_id:
                if op.get("cancel_id") == cancel_id:
                    return op["status"]
                require(op["status"] == "QUEUED" and op.get("order_ref") and not op.get("cancel_id"),
                        "仅可取消本人排队中的订单", 409)
            else:
                if op["status"] in IN_FLIGHT | TERMINAL:
                    if op.pop("needs_auth", False):
                        # 本人恢复参与后只补回核单，不使用旧挑战再次发送。
                        tx.schedule(trip, scope, CHECK, op_id)
                        tx.save(trip)
                    return op["status"]
                slot, leg = next_leg(trip, scope, mid, op["plan"], tx.now)
                require(op["status"] == "PREPARED" and op["until"] > tx.now
                        and op["revision"] == [scope["revision"], person["revision"]]
                        and op["slot"] == slot and op["leg"] == leg, "意图已失效", 409)
            # 替身仅本地验签，不做网络请求。先持久化许可和恢复工作，事务外再发送。
            self.simulator.validate(op_id, subject, op["digest"], proof, cancel_id)
            if cancel_id:
                op["cancel_id"] = cancel_id
            op["status"] = "SUBMITTING"
            tx.schedule(trip, scope, CHECK, op_id, tx.now + 5)
            tx.save(trip)
        try:
            result = await self.simulator.send(op, subject, proof, cancel_id)
        except OSError:
            result = None
        return self._record(scope_id, op_id, result)

    async def process(self, lease):
        require(lease.kind == CHECK)
        with self.store.transaction() as tx:
            trip = tx.load(lease.trip)
            op = trip["scopes"][lease.scope]["operations"][lease.target]
            person = trip["members"][op["member_id"]]
            if person["status"] != "ACTIVE":
                if tx.settle(lease):
                    op["needs_auth"] = True
                    tx.emit(trip, "恢复本人授权后需继续核对模拟原单", [op["member_id"]])
                    tx.save(trip)
                return op["status"]
        try:
            result = await self.simulator.status(lease.target, person["subject"])
        except OSError:
            result = None
        return self._record(lease.scope, lease.target, result, lease)

    def _record(self, scope_id, op_id, result, lease=None):
        with self.store.transaction() as tx:
            trip = tx.load(scope_id)
            if lease and not tx.settle(lease):
                return None
            scope = trip["scopes"][scope_id]
            op = scope["operations"][op_id]
            if op["status"] in TERMINAL:
                return op["status"]
            if result and result["digest"] == op["digest"] and result["version"] > op["version"]:
                op.update({k: result[k] for k in ("version", "status", "order_ref", "request_ref") if k in result})
            elif op["status"] == "SUBMITTING":
                op["status"] = "UNKNOWN"
            if op["status"] in TERMINAL:
                tx.cancel(scope, CHECK, op_id)
                finalize(tx, trip, scope, op, simulated=True)
            elif lease:
                attempt = lease.attempts + 1
                tx.schedule(trip, scope, CHECK, op_id, tx.now + min(300, 5 * 2 ** min(attempt, 6)), attempt)
            tx.save(trip)
            return op["status"]

