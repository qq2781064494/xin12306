"""受控购票：先落库领取一次执行许可，外调不持锁，未知结果只能按原号核对。"""

import asyncio

from .booking_state import CHECK, IN_FLIGHT, LOCAL, finalize, next_leg
from .budget import metered
from .commands import member
from .common import Problem, digest, epoch, iso, require, uid
from .mcp_clients import ToolError
from .negotiation import terms

TERMINAL = {"ISSUED", "FAILED", "CANCELED", "CANCEL_DENIED", "EXPIRED"}
POLL = IN_FLIGHT | {"PREPARING"}


def locate(tx, oid, subject):
    trip = tx.load(oid)
    mid = member(trip, subject)
    scope = next((s for s in trip["scopes"].values() if oid in s["operations"]), None)
    require(scope is not None and scope["operations"][oid]["member_id"] == mid)
    return trip, scope, scope["operations"][oid]


def active(trip, mid):
    require(trip["members"][mid]["status"] == "ACTIVE", "本人参与已暂停", 403)


def public(op, now):
    grant = op.get("grant") or {}
    return dict(id=op["id"], type=op["type"], plan_id=op["plan"], slot=op["slot"],
                original_id=op.get("original_id"), leg=terms(op["leg"]), status=op["status"],
                intent_id=op.get("intent_id"), version=op["version"], expires_at=op.get("expires_at"),
                checked_at=op.get("checked_at"), cancel_eligible=op.get("cancel_eligible", False),
                needs_access=op["status"] not in TERMINAL and (grant.get("until", 0) <= now
                              or op["status"] == "PREPARED" and op.get("read_only", False)),
                needs_review=op.get("needs_review", False))


def _admit(trip, scope, op, now):
    active(trip, op["member_id"])
    if op["type"] == "CANCEL":
        original = scope["operations"][op["original_id"]]
        require(original["status"] in IN_FLIGHT and original.get("cancel_eligible"), "原订单不再允许取消排队", 409)
        return
    mid = op["member_id"]
    verified = scope.get("verification", {})
    require(verified.get("plan_id") == op["plan"] and verified.get("capacity") == "FEASIBLE_AT_CHECK",
            "尚未通过项目票务组合容量检查，请重新核验", 409)
    require(op["revision"] == [scope["revision"], trip["members"][mid]["revision"]], "请核对最新安排", 409)
    slot, leg = next_leg(trip, scope, mid, op["plan"], now)
    require(slot == op["slot"] and terms(leg) == terms(op["leg"]), "乘车段已变化", 409)


def _operation(trip, scope, mid, plan_id, slot, leg, kind, original=None):
    return dict(id=uid(), member_id=mid, plan=plan_id, slot=slot, leg=leg, type=kind, original_id=original,
                slot_id=digest([trip["id"], scope["id"], mid, slot])[:32], status="NEEDS_ACCESS",
                revision=[scope["revision"], trip["members"][mid]["revision"]], version=0)


class BookingExecution:
    def __init__(self, store, client, vault, *, enabled=False):
        self.store, self.client, self.vault, self.enabled = store, client, vault, enabled

    def _require_write(self):
        require(self.enabled, "新购票和取消入口已关闭，原操作仍可核对", 403)

    def open(self, auth, resource, plan_id=None, slot=None):
        self._require_write()
        subject, key = auth
        kind = "PURCHASE" if plan_id else "CANCEL"

        def reserve(tx):
            if kind == "PURCHASE":
                trip = tx.load(resource)
                mid = member(trip, subject)
                scope = trip["scopes"].get(resource)
                require(scope and mid in scope["participants"])
                active(trip, mid)
                old = next((o for o in scope["operations"].values() if o["member_id"] == mid
                            and o.get("type") == kind and o["status"] not in TERMINAL), None)
                if old and old["status"] not in LOCAL:
                    return old["id"]
                index, leg = next_leg(trip, scope, mid, plan_id, tx.now)
                require(index == slot, "只能为下一未购乘车段准备意图", 409)
                if old and old["plan"] == plan_id and old["revision"] == [scope["revision"], trip["members"][mid]["revision"]]:
                    return old["id"]
                if old:
                    old.update(status="EXPIRED", grant=None)
                op = _operation(trip, scope, mid, plan_id, slot, leg, kind)
                _admit(trip, scope, op, tx.now)
            else:
                trip, scope, original = locate(tx, resource, subject)
                mid = original["member_id"]
                require(original["type"] == "PURCHASE")
                old = next((o for o in scope["operations"].values() if o.get("original_id") == resource
                            and o["status"] not in TERMINAL), None)
                if old:
                    return old["id"]
                op = _operation(trip, scope, mid, original["plan"], original["slot"], original["leg"], kind, resource)
                _admit(trip, scope, op, tx.now)
            scope["operations"][op["id"]] = op
            tx.link(trip, op["id"])
            tx.emit(trip, "请本人授权准备购票" if kind == "PURCHASE" else "请本人单独确认取消排队", [mid])
            tx.save(trip)
            return op["id"]
        oid = self.store.command(subject, key, [kind, resource, plan_id, slot], reserve)
        return self.get(subject, oid)

    def get(self, subject, oid):
        with self.store.transaction() as tx:
            return public(locate(tx, oid, subject)[2], tx.now)

    @staticmethod
    def _basis(trip, scope):
        """只绑定会影响提交许可的输入；另一人核单或撤权时，旧组合不再具有执行效力。"""
        return digest([scope["revision"], scope["active"]["id"], scope["fixed"], scope["completed"],
                       {mid: trip["members"][mid]["revision"] for mid in scope["participants"]},
                       {oid: op["status"] for oid, op in scope["operations"].items()}])

    async def _check_group(self, subject, oid):
        with self.store.transaction() as tx:
            trip, scope, op = locate(tx, oid, subject)
            if op["status"] != "PREPARED" or op["type"] == "CANCEL":
                return None
            _admit(trip, scope, op, tx.now)
            require(not any(o["status"] in IN_FLIGHT for o in scope["operations"].values()),
                    "同行成员有在途原单，请核对后继续", 409)
            basis = self._basis(trip, scope)
            now = tx.now
        try:
            buyer = self._token(trip, op, now)
            async def unpaid(path):
                mid = path["member_id"]
                pending = path["legs"][len(scope["fixed"].get(mid, [])):]
                if not pending:
                    return []
                token = buyer if mid == op["member_id"] else self.vault.open(trip, mid, now)
                refs = []
                for leg in pending:
                    result = await self.client.search(token, date=leg["departure"][:10], train_code=leg["train"],
                        start=leg["start"], end=leg["end"], seat_type=leg["seat"], transfer=False)
                    actual = next((p["legs"][0] for p in result["options"]
                                   if len(p["legs"]) == 1 and terms(p["legs"][0]) == terms(leg)), None)
                    require(actual and actual.get("capacity_ref") and actual.get("offer_ref"),
                            "行程或报价已变化，请刷新候选", 409)
                    quote = await self.client.quote(token, actual)
                    require(quote, "报价已变化，请重新协商", 409)
                    refs.append((actual["capacity_ref"], epoch(quote["quote_until"])))
                return refs

            # 不占数据库锁。每一段都使用所属会员自己的查票授权，仅匿名引用参与组合复核。
            async with asyncio.timeout(45):
                with metered(model_limit=0, mcp_limit=21, seconds=45):
                    groups = await asyncio.gather(*(unpaid(p) for p in scope["active"]["paths"]))
                    refs = [r for group in groups for r in group]
                    state = await self.client.capacity(buyer, [ref for ref, _ in refs])
            require(state == "FEASIBLE_AT_CHECK", "当前无法核实全员余票，请重新查票", 409)
            return basis, min(until for _, until in refs)
        except (ToolError, TimeoutError):
            raise Problem("提交前复核暂不可用，请检查本人和同行成员授权", 503) from None

    def _token(self, trip, op, now):
        person = trip["members"][op["member_id"]]
        if person["status"] != "ACTIVE":
            raise ToolError("AUTH")
        return self.vault.unseal(op["id"], person["subject"], op.get("grant"), now)

    async def authorize(self, auth, oid, token, *, follow_only=False):
        subject, key = auth
        with self.store.transaction() as tx:
            trip, scope, op = locate(tx, oid, subject)
            mid = op["member_id"]
            active(trip, mid)
            rev = trip["members"][mid]["revision"]
            require(op["status"] not in TERMINAL, "操作已结束", 409)
            read_only = op["status"] in POLL or follow_only
            require(not read_only or op["status"] not in LOCAL, "尚无可核对的票务意图", 409)
            if not read_only:
                self._require_write()
                _admit(trip, scope, op, tx.now)
        try:
            until = await self.client.authorize(token, subject, op, read_only)
            passengers = await self.client.passengers(token) if (
                not read_only and op["type"] == "PURCHASE" and op["status"] in LOCAL) else []
            # 原短引用绑定此前的委托有效期。续权后按原操作号刷新，不能沿用过期意图引用。
            refreshed = await self.client.status(token, oid) if op["status"] == "PREPARED" else None
        except ToolError as exc:
            raise Problem("请核对本人票务委托", 403 if exc.code == "AUTH" else 503) from None

        def register(tx):
            trip, scope, current = locate(tx, oid, subject)
            active(trip, mid)
            require(trip["members"][mid]["revision"] == rev and current["status"] == op["status"]
                    and epoch(until) > tx.now, "授权期间状态已变化", 409)
            current.update(grant=self.vault.seal(oid, subject, token, until), read_only=read_only,
                           passengers=[digest(p["passenger_ref"]) for p in passengers])
            if refreshed:
                require(self._matches(current, refreshed) and refreshed["version"] >= current["version"],
                        "原意图已变更，请核对", 409)
                if refreshed["businessState"] in ("AWAITING_CONFIRMATION", "CONFIRMED"):
                    self._apply(tx, trip, scope, current, refreshed)
                else:
                    current["status"] = "UNKNOWN"
                    tx.schedule(trip, scope, CHECK, oid)
            if read_only:
                tx.schedule(trip, scope, CHECK, oid)
            elif current["status"] in LOCAL:
                current["status"] = "NEEDS_PASSENGER" if current["type"] == "PURCHASE" else "READY_TO_PREPARE"
            tx.save(trip)
            return oid
        self.store.command(subject, key, ["booking-access", oid, digest(token)], register)
        return dict(self.get(subject, oid), passengers=passengers)

    async def send(self, auth, oid, *, passenger=None, proof=None, version=None):
        self._require_write()
        subject, key = auth
        submit = proof is not None
        checked = await self._check_group(subject, oid) if submit else None
        permit = None

        def claim(tx):
            nonlocal permit
            trip, scope, op = locate(tx, oid, subject)
            if op["status"] in POLL | TERMINAL:
                return oid
            _admit(trip, scope, op, tx.now)
            try:
                token = self._token(trip, op, tx.now)
            except ToolError:
                raise Problem("需要本人重新授权", 403) from None
            require(not op.get("read_only"), "核对委托不能用于写入", 403)
            if submit:
                if op["type"] == "PURCHASE":
                    require(checked and checked[0] == self._basis(trip, scope) and checked[1] > tx.now,
                            "复核期间行程、订单或报价已改变", 409)
                # 确认后的回查可能先于浏览器到达；同版只有已确认时才可交由票务端验凭。
                require(op["status"] == "PREPARED" and epoch(op["expires_at"]) > tx.now
                        and (version > op["version"] or version == op["version"] and op.get("confirmed")),
                        "票务确认已失效", 409)
                op.update(status="SUBMITTING", submitted=True)
            else:
                require(op["status"] in ("NEEDS_PASSENGER", "READY_TO_PREPARE"), "准备阶段已过", 409)
                if op["type"] == "PURCHASE":
                    require(passenger and digest(passenger) in op["passengers"], "请重新选择本人乘车人", 403)
                    op["passenger_hash"] = digest(passenger)
                else:
                    require(passenger is None, "取消操作不需要乘车人", 422)
                op["status"] = "PREPARING"
            op["started"] = tx.now
            permit = (op, token)
            # 锁内只保存操作阶段和后继核对；不保存验证码、短时凭据或票务请求体。
            tx.schedule(trip, scope, CHECK, oid, tx.now + 5)
            tx.save(trip)
            return oid
        self.store.command(subject, key, ["submit" if submit else "prepare", oid,
                                         digest(proof or passenger), version], claim)
        if permit:
            op, token = permit
            try:
                result = (await self.client.submit(token, op, proof, version) if submit
                          else await self.client.prepare(token, op, passenger))
                self._record(oid, subject, result)
            except ToolError as exc:
                # CHANGED 仅在写请求发出前的精确报价或可取消性检查失败时产生。
                self._record(oid, subject, None, error=exc.code)
        return self.get(subject, oid)

    def reconcile(self, auth, oid):
        subject, key = auth
        def request(tx):
            trip, scope, op = locate(tx, oid, subject)
            active(trip, op["member_id"])
            if op["status"] in POLL | {"PREPARED"}:
                tx.schedule(trip, scope, CHECK, oid)
            return oid
        self.store.command(subject, key, ["check", oid], request)
        return self.get(subject, oid)

    async def process(self, lease):
        with self.store.transaction() as tx:
            trip = tx.load(lease.trip)
            op = trip["scopes"][lease.scope]["operations"][lease.target]
            person = trip["members"][op["member_id"]]
            if person["status"] != "ACTIVE":
                if tx.settle(lease):
                    op["grant"] = None
                    tx.save(trip)
                return
            try:
                token = self._token(trip, op, tx.now)
            except ToolError:
                token = None
            subject = person["subject"]
        try:
            if not token:
                raise ToolError("AUTH")
            result = await self.client.status(token, lease.target)
            self._record(lease.target, subject, result, lease=lease)
        except ToolError as exc:
            self._record(lease.target, subject, None, lease=lease, error=exc.code)

    def _record(self, oid, subject, result, *, lease=None, error=None):
        with self.store.transaction() as tx:
            # 回执可以迟于撤权或退出。依据原操作号入账，不接受新授权，不依赖当前计划指针。
            trip = tx.load(oid)
            scope = next(s for s in trip["scopes"].values() if oid in s["operations"])
            op = scope["operations"][oid]
            mid = op["member_id"]
            if lease and not tx.settle(lease):
                return
            require(trip["members"][mid]["subject"] == subject)
            if op["status"] in TERMINAL:
                return
            previous = op["status"]
            if result and result["version"] >= op["version"] and self._matches(op, result):
                self._apply(tx, trip, scope, op, result)
            elif previous == "PREPARING" and not op.get("submitted") and error in ("BEFORE_WRITE", "NOT_FOUND"):
                # 没有执行提交许可。即使准备回执丢失，也只能以同一操作号再次准备，
                # 票务端按原始内容摘要拒绝不同乘车人或行程，绝不从此路径再次提交。
                op.update(status="NEEDS_ACCESS", grant=None, passengers=[])
            elif error == "CHANGED" and previous == "PREPARING":
                op["status"] = "FAILED" if op["type"] == "PURCHASE" else "CANCEL_DENIED"
            elif previous == "SUBMITTING":
                op["status"] = "UNKNOWN"
            if error == "AUTH":
                op["grant"] = None
                tx.emit(trip, "票务授权已到期，请本人恢复后核对原单", [mid])
            if op["status"] in TERMINAL:
                op.update(grant=None, passengers=[], cancel_eligible=False)
                tx.cancel(scope, CHECK, oid)
                if op["type"] == "PURCHASE" and op["status"] != "EXPIRED":
                    for cancel in scope["operations"].values():
                        if cancel.get("original_id") == oid and cancel["status"] in LOCAL:
                            cancel.update(status="EXPIRED", grant=None, passengers=[])
                    finalize(tx, trip, scope, op)
                elif op["type"] == "CANCEL":
                    # 取消操作的终态与原订单分开，必须再核原单，不能把取消申请当作取消成功。
                    tx.schedule(trip, scope, CHECK, op["original_id"])
            elif op.get("grant") and trip["members"][mid]["status"] == "ACTIVE":
                attempt = lease.attempts + 1 if lease else 0
                if op["status"] == "PREPARED":
                    due = max(tx.now + 5, epoch(op["expires_at"]))
                else:
                    due = tx.now + (2, 5, 10, 30, 60, 120, 300)[min(attempt, 6)]
                tx.schedule(trip, scope, CHECK, oid, due, attempt)
                if tx.now - op.get("started", tx.now) >= 600 and not op.get("needs_review"):
                    op["needs_review"] = True
                    tx.emit(trip, "原操作仍未核清，需要本人核对", [mid])
            if op["status"] != previous:
                tx.emit(trip, "本人票务操作状态已更新", [mid])
            tx.save(trip)

    @staticmethod
    def _matches(op, result):
        leg = op["leg"]
        return (result.get("operationId") == op["id"] and result.get("operationType") == op["type"]
                and (op["type"] == "CANCEL" or result.get("slotId") == op["slot_id"])
                and all(result.get(k) == leg[v] for k, v in (("trainCode", "train"), ("runDate", "run_date"),
                        ("start", "start"), ("end", "end"), ("seatType", "seat"), ("unitPriceCents", "price")))
                and result.get("quantity") == 1 and result.get("totalCents") == leg["price"]
                and epoch(result["departureDateTime"]) == epoch(leg["departure"])
                and epoch(result["arrivalDateTime"]) == epoch(leg["arrival"])
                and (not op.get("intent_id") or result.get("intentId") == op["intent_id"]))

    @staticmethod
    def _apply(tx, trip, scope, op, result):
        state = result["businessState"]
        op.update(version=result["version"], checked_at=iso(tx.now), confirmed=state == "CONFIRMED",
                  cancel_eligible=result.get("cancelEligible") is True,
                  intent_id=result["intentId"], intent_ref=result["intentRef"], expires_at=result["expiresAt"])
        if state in ("AWAITING_CONFIRMATION", "CONFIRMED") and not op.get("submitted"):
            op["status"] = "PREPARED"
        elif op["type"] == "CANCEL" and state in ("CANCELED", "CANCEL_DENIED", "EXPIRED") and result["operationTerminal"]:
            op["status"] = state
        elif op["type"] == "PURCHASE" and state == "ISSUED" and result["orderTerminal"]:
            op["status"] = "ISSUED"
        elif state == "EXPIRED" and result["operationTerminal"] and result["safeToRebook"]:
            op["status"] = "EXPIRED"
        elif result.get("operationTerminal") and result.get("safeToRebook"):
            op["status"] = "CANCELED" if state == "CANCELED" else "FAILED"
        elif state in ("WAITING", "QUEUED"):
            op["status"] = "QUEUED"
        elif state in ("ACCEPTED", "PROCESSING", "ISSUING"):
            op["status"] = "ACCEPTED"
        else:
            op["status"] = "UNKNOWN"
