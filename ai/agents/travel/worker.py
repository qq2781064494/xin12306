"""领取、恢复、事务外工具调用、短事务提交。API 进程不承担后台定时任务。"""

import asyncio
import logging
from contextlib import suppress

from .budget import metered
from .common import deadline, epoch, iso, uid
from .mcp_clients import ToolError, recheck_leg
from .negotiation import capacity, current, departure, option
from .personal import PersonalAgent
from .replanning import change, closed, invalidate, promote, reconcile, revise_commitment
from .tool_plan import STOP, TRANSFER, select_search
from .wakeup import listen

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, store, tickets, vault, *, simulated=False, max_rounds=3, replay=None, enabled=True, model=None,
                 booking=None):
        self.store, self.tickets, self.vault = store, tickets, vault
        self.personal = PersonalAgent(tickets, model)
        self.model = model
        self.simulated, self.max_rounds, self.enabled = simulated, max_rounds, enabled
        self.reconciler = replay if simulated else booking

    def token(self, trip, mid, now):
        return mid if self.simulated else self.vault.open(trip, mid, now)

    def read(self, lease):
        with self.store.transaction() as tx:
            trip = tx.load(lease.trip)
            return trip, tx.now

    async def check(self, trip, scope, path, now):
        mid = path["member_id"]
        fixed = scope["fixed"].get(mid, [])
        legs = list(fixed)
        try:
            for leg in path["legs"][len(fixed):]:
                # 核价前再次检查委托，不能让另一份授权沿用当前 MCP 会话。
                found, quote = await recheck_leg(self.tickets, self.token(trip, mid, now), leg,
                                                 current_token=lambda: self.token(trip, mid, now))
                if not found:
                    return mid, None, "CHANGED"
                if "offer_ref" in found:
                    if not quote:
                        return mid, None, "CHANGED"
                    found = dict(found, **quote)
                legs.append(found)
        except ToolError as exc:
            return mid, None, exc.code
        return mid, option(mid, legs), None

    async def external(self, lease, trip, now):
        scope = trip["scopes"][lease.scope]
        if closed(scope, now) or not self.enabled:
            return None
        if lease.kind == "solve":
            # 整轮推理在事务之外；票务令牌不会进入私人代理的模型输入。
            return await self.personal.negotiate(trip, scope, now, self.max_rounds)
        if lease.kind == "search":
            mid = lease.target
            if mid not in scope["mandates"] or trip["members"][mid]["status"] != "ACTIVE":
                return None
            active = current(scope, mid)
            # 查票端会过滤已发车列车，此后依赖本人反馈，不能从查询缺席推断失票或已到达。
            if active and departure(active) <= now and not scope["fixed"].get(mid):
                return {"departed": True}
            plan = None
            try:
                fixed = scope["fixed"].get(mid)
                complete = fixed and fixed[-1]["end"] == scope["destination"]
                # 完整已购段不再查票；发起模型计划前先校验本人的短期访问权。
                token = "" if complete else self.token(trip, mid, now)
                plan = await select_search(self.model, scope, mid, now)
                if plan["action"] not in ("READ", "KEEP"):
                    return {"deferred": True, "plan": plan}
                if plan["calls"]:
                    # 慢模型运行期间可能撤权、修改委托或收到迟到出票，不得再调用旧工具。
                    latest, now = await asyncio.to_thread(self.read, lease)
                    updated = latest["scopes"][lease.scope]
                    if (updated["revision"] != scope["revision"] or closed(updated, now)
                            or latest["members"][mid]["revision"] != trip["members"][mid]["revision"]
                            or updated["operations"] != scope["operations"]):
                        return {"stale": True}
                    token = self.token(latest, mid, now)
                query = scope
                if not fixed and TRANSFER not in plan["steps"]:
                    mandate = dict(scope["mandates"][mid], transfer=False)
                    query = dict(scope, mandates={**scope["mandates"], mid: mandate})
                result = await self.personal.run(query, mid, token, now)
                return dict(result, plan=plan)
            except ToolError as exc:
                return {"error": exc.code, "plan": plan}
        if lease.kind == "verify":
            plan = scope["pending"]
            if plan and plan["id"] == lease.target and epoch(plan["expires_at"]) > now:
                rows = await asyncio.gather(*(self.check(trip, scope, p, now) for p in plan["paths"]))
                available = [(mid, leg) for mid, path, error in rows if not error
                             for leg in path["legs"][len(scope["fixed"].get(mid, [])):]]
                group = None
                if available and all("capacity_ref" in leg for _, leg in available) and not any(r[2] for r in rows):
                    try:
                        grant = self.token(trip, available[0][0], now)
                        group = await self.tickets.capacity(grant, [leg["capacity_ref"] for _, leg in available])
                    except ToolError:
                        group = "UNAVAILABLE"
                return {"rows": rows, "capacity": group}
        return None

    @staticmethod
    def retry(tx, trip, scope, lease):
        delay = (5, 30, 120, 900)[min(lease.attempts, 3)]
        tx.schedule(trip, scope, lease.kind, lease.target, tx.now + delay, lease.attempts + 1)

    def search_result(self, tx, trip, scope, lease, result):
        mid = lease.target
        if not result:
            return
        if result.get("plan"):
            scope.setdefault("tool_plans", {})[mid] = result["plan"]
        pending = scope.get("expansion", {}).get("pending", [])
        if mid in pending:
            pending.remove(mid)
            if not pending:
                tx.schedule(trip, scope, "solve")
        if result.get("deferred"):
            action = result["plan"]["action"]
            scope["waiting"][mid] = STOP[action]
            if action == "WAIT":
                tx.schedule(trip, scope, "search", mid, tx.now + 900)
            return
        if result.get("departed"):
            scope["waiting"][mid] = "计划发车时间已过，请本人确认行程进展"
            tx.emit(trip, scope["waiting"][mid], [mid])
            return
        error = result.get("error")
        if error:
            if error == "AUTH":
                trip["members"][mid]["grant"] = None
                message = "需要本人重新授权查票"
            else:
                self.retry(tx, trip, scope, lease)
                message = "票务暂不可查，保留上次结果" if error == "UNAVAILABLE" else "票务工具契约不兼容"
            if scope["waiting"].get(mid) != message:
                scope["waiting"][mid] = message
                change(tx, trip, scope, "等待成员处理或票务恢复", block=[mid])
                tx.emit(trip, message, [mid])
            return
        old = scope["options"].get(mid)
        new = result["options"]
        scope["checks"][mid] = {k: result[k] for k in ("observed_at", "coverage", "truncated")}
        if result["coverage"] in ("PENDING_GENERATION", "OUTSIDE_WINDOW", "NOT_COVERED"):
            # 权威窗口外的空结果不是售罄，不能覆盖上次真实观测或启动全组扩搜。
            message = "票务数据未覆盖本次区间，请核对车站" if result["coverage"] == "NOT_COVERED" else "等待运行图开放"
            if scope["waiting"].get(mid) != message:
                scope["waiting"][mid] = message
                change(tx, trip, scope, "等待票务覆盖", block=[mid] if scope["active"] else [])
                tx.emit(trip, message, [mid])
            due = epoch(result["next_check"]) if result.get("next_check") else tx.now + 900
            if result["coverage"] != "NOT_COVERED" and due < deadline(scope["date"]):
                tx.schedule(trip, scope, "search", mid, max(tx.now + 30, due))
            return
        scope["options"][mid] = new
        if result["coverage"] == "OUTSIDE_MANDATE":
            scope["waiting"][mid] = "已购段后没有符合授权时间的换乘，请本人调整委托"
            change(tx, trip, scope, "等待本人调整换乘条件", block=[mid])
            tx.emit(trip, scope["waiting"][mid], [mid])
            return
        was_waiting = scope["waiting"].pop(mid, None)
        active = current(scope, mid)
        def signature(paths):
            # 未降至共同需求以下的余量变化不是改约；此处只比较条款，容量在下方独立重验。
            return [p["id"] for p in paths or []]
        # 观测时间独自变化时不使待签方案过期。不把未覆盖或无候选误报为售罄。
        if old is None or signature(old) != signature(new) or was_waiting:
            lost = active and not any(p["id"] == active["id"] for p in new)
            if new and result["action"] == "PROPOSE":
                scope["messages"].append(dict(id=uid(), at=tx.now, sender=mid, source="AGENT",
                    action="PROPOSE", option=new[0]["id"], base=(scope["active"] or {}).get("version", 0)))
            if scope["choices"].get(mid) not in {p["id"] for p in new}:
                scope["choices"].pop(mid, None)
            change(tx, trip, scope, "正在比较候选" if new else "等待补充可行候选",
                   block=[mid] if lost else [], source="arrival:" + mid, reset=bool(was_waiting))
            tx.emit(trip, "本人候选已更新" if new else "已查范围内暂无符合条件的车次", [mid])
        elif scope["pending"] or scope["active"]:
            plan = scope["pending"] or scope["active"]
            updated = {p["id"]: p for p in new}
            paths = [updated.get(p["id"], p) for p in plan["paths"]]
            if capacity(paths, scope["fixed"]) == "INSUFFICIENT" and mid not in scope["blocked"]:
                change(tx, trip, scope, "未购成员的合计余票不足", block=[mid], source="arrival:" + mid)
                tx.emit(trip, scope["reason"], scope["participants"])
        if not scope["fixed"].get(mid) or scope["fixed"][mid][-1]["end"] != scope["destination"]:
            tx.schedule(trip, scope, "search", mid, tx.now + (300 if deadline(scope["date"]) - tx.now < 86400 else 900))

    def verified(self, tx, trip, scope, lease, verification):
        plan = scope["pending"]
        if not verification or not plan or plan["id"] != lease.target:
            return
        results, group = verification["rows"], verification["capacity"]
        errors = {m: error for m, _, error in results if error}
        for mid, path, error in results:
            if not error and any("quote_until" in leg and epoch(leg["quote_until"]) <= tx.now
                                 for leg in path["legs"][len(scope["fixed"].get(mid, [])):]):
                errors[mid] = "UNAVAILABLE"
        # 最后一轮查询可能跨过委托截止线。不能把请求开始时有效当成提交时仍有效。
        if not self.simulated:
            for mid in scope["participants"]:
                grant = trip["members"][mid]["grant"]
                if not grant or grant["until"] <= tx.now:
                    errors[mid] = "AUTH"
        for mid, error in errors.items():
            if error == "AUTH":
                trip["members"][mid]["grant"] = None
                scope["waiting"][mid] = "需要本人重新授权查票"
                tx.emit(trip, scope["waiting"][mid], [mid])
        if errors:
            if all(e == "UNAVAILABLE" for e in errors.values()):
                # 只读复核超时保留有效签名，按原候选重查；截止工作仍可独立作废版本。
                scope["reason"] = "票务暂不可查，等待重新复核"
                self.retry(tx, trip, scope, lease)
                return
            retry = [m for m, e in errors.items() if e != "AUTH"]
            change(tx, trip, scope, "复核未通过，正在更新受影响的行程", block=errors, search=retry)
            tx.emit(trip, scope["reason"], scope["participants"])
            return
        if group in ("UNAVAILABLE", "UNVERIFIED"):
            scope["reason"] = "尚无法核实组合余票，等待按原方案复查"
            self.retry(tx, trip, scope, lease)
            return
        if group == "INFEASIBLE":
            # 对确实不可售的组合冷却五分钟；不影响同一成员的其他合法选项。
            scope.setdefault("unavailable_plans", {})[plan["digest"]] = tx.now + 300
            unpaid = [m for m, path, _ in results if len(path["legs"]) > len(scope["fixed"].get(m, []))]
            change(tx, trip, scope, "组合余票不足，正在寻找其他方案", block=unpaid)
            tx.schedule(trip, scope, "retry_capacity", plan["id"], tx.now + 300)
            tx.emit(trip, scope["reason"], scope["participants"])
            return
        if promote(tx, trip, scope, plan, [path for _, path, _ in results]):
            scope["verification"] = dict(plan_id=plan["id"], at=iso(tx.now), capacity=group,
                                         paths={mid: path for mid, path, _ in results})
        else:
            change(tx, trip, scope, "条款或可用席位已变化", block=scope["participants"], search=scope["participants"])

    @staticmethod
    def timer(tx, trip, scope, lease):
        if lease.kind == "deadline":
            if not scope["closed"]:
                invalidate(tx, scope)
                scope["reason"] = "出行日已结束"
                tx.emit(trip, scope["reason"], scope["participants"])
            return
        if lease.kind == "expire_plan":
            plan = scope["pending"]
            if plan and plan["id"] == lease.target and epoch(plan["expires_at"]) <= tx.now:
                invalidate(tx, scope)
                scope["reason"] = "确认已到期，请重新提案"
                tx.emit(trip, scope["reason"], scope["participants"])
            return
        c = scope["commitments"].get(lease.target)
        if c and c["status"] == "PENDING":
            if tx.now >= epoch(c["expires_at"]):
                revise_commitment(tx, trip, scope, c, "EXPIRED")
            elif lease.kind == "remind":
                tx.emit(trip, "陪同请求还有 5 分钟到期", [c["provider"]])

    def finish(self, lease, snapshot, result, trace=None):
        with self.store.transaction() as tx:
            trip = tx.load(lease.trip)
            if not tx.settle(lease):
                return False
            scope = trip["scopes"][lease.scope]
            if lease.kind == "deadline":
                self.timer(tx, trip, scope, lease)
            elif closed(scope, tx.now):
                return False
            elif lease.kind in ("expire_plan", "expire_promise", "remind"):
                self.timer(tx, trip, scope, lease)
            elif lease.kind == "retry_capacity":
                if not scope["pending"] and scope.get("unavailable_plans"):
                    tx.schedule(trip, scope, "solve")
            elif not self.enabled:
                self.retry(tx, trip, scope, lease)
            elif lease.kind == "solve":
                before = snapshot["scopes"][lease.scope]
                people = scope["participants"]
                # 待签正文已冻结。重放的唤醒不能清空已采纳的建议或在切换版本后重新送签。
                if scope["pending"] or before["pending"] or before["active"] != scope["active"]:
                    return False
                if (scope["revision"] != before["revision"] or before["participants"] != people
                        or any(snapshot["members"][m]["revision"] != trip["members"][m]["revision"] for m in people)):
                    tx.schedule(trip, scope, "solve")
                    return False
                # 同一份输入重复唤醒时复用已验证结果，只在证据发生改变时通知本人。
                for m, decision in (result or {}).items():
                    if decision != scope.get("decisions", {}).get(m):
                        tx.emit(trip, "你的出行建议已更新", [m])
                scope["decisions"] = result or {}
                scope["decision_revision"] = scope["revision"]
                previous = scope["reason"]
                reconcile(tx, trip, scope, self.max_rounds)
                if scope["reason"] and previous != scope["reason"] and not scope["pending"]:
                    tx.emit(trip, scope["reason"], scope["participants"])
            elif lease.kind == "search":
                # 个人查询只读自己的输入，队友的正常并发返回不应引起全组重复查票。
                m = lease.target
                old = snapshot["scopes"][scope["id"]]
                if ((result and result.get("stale")) or snapshot["members"][m]["revision"] != trip["members"][m]["revision"]
                        or old["mandates"].get(m) != scope["mandates"].get(m)
                        or old["fixed"].get(m) != scope["fixed"].get(m)
                        or old["operations"] != scope["operations"]):
                    if m in scope["mandates"] and trip["members"][m]["status"] == "ACTIVE":
                        tx.schedule(trip, scope, "search", m)
                else:
                    self.search_result(tx, trip, scope, lease, result)
            elif lease.kind == "verify":
                before = snapshot["scopes"][scope["id"]]
                if scope["revision"] == before["revision"] and all(
                        snapshot["members"][m]["revision"] == trip["members"][m]["revision"] for m in scope["participants"]):
                    self.verified(tx, trip, scope, lease, result)
                elif scope["pending"] and scope["pending"]["id"] == lease.target:
                    tx.schedule(trip, scope, "verify", lease.target)
            if trace is not None:
                # 保留有限的可审计运行摘要，不存原始私聊、凭据、模型输出或票务参数。
                history = scope.setdefault("runs", [])
                history.append(dict(trace, at=iso(tx.now), stage=lease.kind, epoch=lease.epoch,
                                    revision=scope["revision"], target=lease.target if lease.kind == "search" else None))
                del history[:-64]
            tx.save(trip)
            return True

    async def heartbeat(self, lease):
        while True:
            await asyncio.sleep(self.store.lease_seconds / 3)
            if not await asyncio.to_thread(self.store.renew, lease):
                return

    async def process(self, lease):
        heartbeat = asyncio.create_task(self.heartbeat(lease))
        try:
            if lease.kind == "reconcile_booking":
                if not self.reconciler:
                    raise RuntimeError("缺少核单执行器，保留工作项")
                return await self.reconciler.process(lease)
            snapshot, now = await asyncio.to_thread(self.read, lease)
            # 五人各两段的最终查票与报价各十次，另有一次整体容量核验。
            with metered(mcp_limit=21 if lease.kind == "verify" else 10) as budget:
                result = await self.external(lease, snapshot, now)
                return await asyncio.to_thread(self.finish, lease, snapshot, result, budget.snapshot())
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat

    async def once(self):
        lease = await asyncio.to_thread(self.store.claim, uid())
        if not lease:
            return False
        await self.process(lease)
        return True

    async def serve(self, poll_seconds):
        slots = 4
        idle = asyncio.Lock()

        async def take():
            # 只有一个空闲槽负责等通知和查库。领取成功就让下一槽接手，不提前占用租约。
            async with idle:
                while True:
                    ready.clear()  # 先清提示，再查已提交的工作，查询期间的新提示会保留。
                    lease = await asyncio.to_thread(self.store.claim, uid())
                    if lease:
                        return lease
                    # 将原来每轮集中发出的四次空查均匀分布，未来任务和异机提交也会被发现。
                    with suppress(TimeoutError):
                        async with asyncio.timeout(poll_seconds / slots):
                            await ready.wait()

        async def consume():
            while True:
                try:
                    await self.process(await take())
                except Exception as exc:
                    log.error("任务未结算，将在租约到期后恢复：%s", type(exc).__name__)
                    await asyncio.sleep(poll_seconds)

        with listen(self.store.wake_path) as ready:
            await asyncio.gather(*(consume() for _ in range(slots)))
