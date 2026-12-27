"""离线可靠性回放：真实 SQLite Store / Worker / 协商器，模拟时钟、候选和票务回执。

每题从空库开始。routes 各行依次为成员、起点、车次、出发、到站、可选余票、可选始发日。
events 是顺序执行的事件；read 仅追加观测快照，同一个字段可在多个时点观测。
这里不读取题号、标准答案或测试代码，也没有模型、网络和真实购票入口。
"""

import asyncio
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import jwt
import sqlalchemy as sa

from travel import commands, views
from travel.access import Vault
from travel.api import create_app
from travel.common import Problem, epoch, iso
from travel.execution import CHECK, ReplayExecution, SimulatedTicketing
from travel.mcp_clients import ToolError
from travel.negotiation import eligible, evaluate, fingerprint, option
from travel.replanning import new_scope
from travel.storage import Store, events, inbox, jobs, receipts, schema
from travel.worker import Worker


def _subject(actor):
    # 和正式 Gateway 一样，仅在断言中传字符串会员号；A/B 是题面昵称。
    return str(ord(actor))


class _Crash(Exception):
    """只在明确的故障注入点中断当前事务，绝不吞掉其他异常。"""


class _Replay:
    def __init__(self, folder, data):
        self.url = "sqlite:///" + str(Path(folder) / "task.db")
        self.now = epoch(data.get("clock", "2031-03-21T10:00:00+08:00"))
        self.lease_seconds = data.get("lease_seconds", 10)
        self.sim = SimulatedTicketing(lambda: self.now, queued=data.get("queued", False))
        self.observed, self.routes, self.ids = {}, {}, {}
        self.errors, self.reads = [], []
        self.outage = False
        self.auth = data.get("auth", False)
        self.secret, self.vault_secret = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
        self.tokens, self.faults, self.cursors, self.operations = {}, {}, {}, {}
        self.responses, self.feed_sizes, self.contenders, self.renewals = [], [], [], []
        self.enabled, self.check_offline = True, False
        self.failures = 0
        self.remembered = None
        self.start_reads = 0
        self.scopes = {}
        self.restart()

    def restart(self):
        # 重启仅重建本地运行态；模拟票务方保留已受理订单，不能重发。
        self.store = Store(self.url, clock=lambda: self.now, lease_seconds=self.lease_seconds)
        self.execution = ReplayExecution(self.store, self.sim)
        self.vault = Vault(self.vault_secret) if self.auth else None
        self.app = None
        self.worker = Worker(self.store, self, self.vault, simulated=not self.auth,
                             replay=self.execution, model=None, enabled=self.enabled)

    def seed(self, data):
        schema.create_all(self.store.engine)
        with self.store.transaction() as tx:
            self.setup(tx, data)

    def setup(self, tx, data, trip=None):
        people = list(dict.fromkeys(row[0] for row in data["routes"]))
        goal = dict(title="去程" if trip is None else "返程", date=data.get("date", "2031-03-22"),
                    destination=data.get("end", "上海虹桥"), latest=data.get("latest", "14:00"),
                    max_gap=data.get("gap", 30), same_train=data.get("same_train", False))
        if trip is None:
            first = people[0]
            info = commands.create(tx, _subject(first), dict(goal, alias=first))
            self.tid = info["trip_id"]
            trip = tx.load(self.tid)
            self.ids[first] = trip["owner"]
            for actor in people[1:]:
                self.ids[actor] = commands.join(tx, trip, _subject(actor), actor)
            scope = trip["scopes"][info["scope_id"]]
            scope["participants"] = list(self.ids.values())
        else:
            scope = new_scope(tx, trip, goal, [self.ids[m] for m in people])
        self.sid = scope["id"]
        self.scopes["outbound" if self.sid == trip["outbound"] else "return"] = self.sid
        for actor, start, train, dep, arr, *extra in data["routes"]:
            mid = self.ids[actor]
            leg = dict(train=train, start=start, end=goal["destination"], seat="2", price=10000,
                       stock=extra[0] if extra else 3, ticket_id=train,
                       run_date=extra[1] if len(extra) > 1 else goal["date"],
                       departure=f"{goal['date']}T{dep}:00+08:00", arrival=f"{goal['date']}T{arr}:00+08:00")
            self.routes.setdefault((mid, goal["date"], start, leg["end"]), []).append(leg)
            scope["options"].setdefault(mid, []).append(option(mid, [leg]))
            scope["mandates"][mid] = dict(scope_id=self.sid, revision=1, start=start, seat_type="2",
                earliest="00:00", latest="23:59", budget=None, transfer=False, min_transfer=20,
                solo_wait=data.get("solo", {}).get(actor, 30), accompanied_wait=30, share=True, prefer_late=False)
        tx.save(trip)

    async def search(self, token, *, date, start, end, seat_type, transfer, train_code=None):
        # 只返回本题、本人、本次区间的模拟票务数据；统计每次查询便于发现无关重查。
        if self.auth:
            actor, until = self.tokens[token]
            if until <= self.now:
                raise ToolError("AUTH")
            token = self.ids[actor]
        self.reads.append((token, start))
        if self.outage:
            raise ToolError("UNAVAILABLE")
        if token in self.faults:
            raise ToolError(self.faults[token])
        legs = self.routes.get((token, date, start, end), [])
        return dict(options=[{"legs": [leg]} for leg in legs if leg["stock"] and
                             leg["seat"] == seat_type and (not train_code or train_code == leg["train"])],
                    observed_at=iso(self.now), coverage="SIMULATED", truncated=False)

    async def validate_access(self, token, subject):
        # 唯一替换的是票务授权桥；加解密、注册和过期处理由正式 API、Vault 和 Worker 完成。
        actor, until = self.tokens[token]
        if _subject(actor) != subject or until <= self.now:
            raise ToolError("AUTH")
        return iso(until)

    async def request(self, actor, action, key, fields=None):
        if self.app is None:
            self.app = create_app(self.store, self, self.vault, self.secret, simulated=not self.auth)
        # JWT 接口按当前系统时钟验签；题目模拟时钟只推进旅行和票务业务。
        now = int(time.time())
        assertion = jwt.encode(dict(sub=_subject(actor), iat=now, exp=now + 30, aud="xin12306-agent"),
                               self.secret, algorithm="HS256")
        headers = {"X-Agent-Assertion": assertion, "X-Operation-Id": "replay__" + key}
        method, path, body = "POST", f"trips/{self.tid}", fields or {}
        match action:
            case "pause" | "leave" | "resume":
                path += "/me/" + action
            case "invite":
                path += "/invitations"
            case "join":
                path, body = f"invitations/{self.invite}/accept", {"alias": actor}
            case "feed":
                method, path = "GET", path + "/events?after=" + str(self.cursors.get(actor, 0))
            case "access":
                token = "tmcp_" + secrets.token_urlsafe(32)
                self.tokens[token] = (actor, self.now + body["ttl"])
                method, path, body = "PUT", path + "/me/access", {"access_token": token}
            case "mandate":
                method, path = "PUT", path + "/me/mandate"
                body = {"scope_id": self.sid, "revision": 1, "share": True} | body
            case "refresh":
                path, body = f"scopes/{self.sid}/proposals", {"refresh": True, "base_version": 0}
            case "confirm" | "decline":
                path = f"proposals/{self.remembered['id']}/decisions"
                body = {"decision": action.upper(), "digest": self.remembered["digest"]} | body
            case _:
                raise ValueError("未知 API 动作")
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://offline/agent-api/") as client:
            response = await client.request(method, path, json=body, headers=headers)
        self.responses.append(response.status_code)
        if response.is_success:
            result = response.json()
            if action == "feed":
                self.cursors[actor] = result["cursor"]
                self.feed_sizes.append(len(result["events"]))
            elif action == "invite":
                self.invite = result["invitation_id"]
            elif action == "join":
                with self.store.transaction() as tx:
                    self.ids[actor] = commands.member(tx.load(self.tid), _subject(actor))

    def check_selected(self, scope):
        # 不另行求解，只复核本次待签或未阻断的现行条款。已购前缀不受模拟余票变化影响。
        plan = scope["pending"] or (None if scope["blocked"] else scope["active"])
        if not plan:
            return None
        paths = []
        for path in plan["paths"]:
            mid = path["member_id"]
            mandate = scope["mandates"].get(mid)
            if not mandate or not mandate["share"]:
                return False
            fixed = scope["fixed"].get(mid, [])
            legs = list(path["legs"][:len(fixed)])
            for chosen in path["legs"][len(fixed):]:
                key = mid, chosen["departure"][:10], chosen["start"], chosen["end"]
                live = next((leg for leg in self.routes.get(key, []) if (leg["train"], leg["run_date"], leg["seat"]) ==
                             (chosen["train"], chosen["run_date"], chosen["seat"])), None)
                if not live:
                    return False
                legs.append(live)
            if not eligible(scope, mandate, legs, fixed, self.now):
                return False
            paths.append(option(mid, legs))
        if sorted(p["member_id"] for p in paths) != sorted(scope["participants"]):
            return False
        checked, _ = evaluate(scope, paths)
        return bool(checked and all(c["accepted"] for c in checked["conditions"])
                    and fingerprint(checked) == plan["digest"])

    def observe(self, tx, trip, scope, fields):
        # 仅导出确定性的状态、计数、成员别名与车次；随机 ID、凭据和票务回执正文不出库。
        def aliases(ids):
            return sorted(trip["members"][m]["alias"] for m in ids)

        pending, active = scope["pending"] or {}, scope["active"] or {}
        outbound = trip["scopes"][trip["outbound"]]["active"] or {}
        records = tx.conn.execute(sa.select(jobs).where(jobs.c.scope == self.sid)).all()

        def delays(kind):
            return sorted(r.due - tx.now for r in records if r.kind == kind)

        values = dict(
            active=active.get("gap"), draft=pending.get("gap"),
            versions=scope["version"], outbound_version=outbound.get("version"),
            gaps=sorted(p["gap"] for p in scope["alternatives"]),
            path=sorted(leg["train"] for p in pending.get("paths", []) for leg in p["legs"]),
            runs=sorted(leg["run_date"] for p in pending.get("paths", []) for leg in p["legs"]),
            fixed=sorted(leg["train"] for path in scope["fixed"].values() for leg in path),
            waiting=aliases(scope["waiting"]), blocked=aliases(scope["blocked"]),
            signed=aliases(pending.get("confirmed", [])), confirm=aliases(scope["impact"].get("confirm", [])),
            changed=aliases(pending.get("changed", [])), recheck=aliases(scope["impact"].get("recheck", [])),
            providers=aliases(c["provider"] for c in pending.get("conditions", [])),
            asked=aliases(c["provider"] for c in scope["commitments"].values() if c["status"] == "PENDING"),
            active_path=sorted(leg["train"] for p in active.get("paths", []) for leg in p["legs"]),
            chosen=aliases(scope["choices"]), shared=aliases(m for m, a in scope["mandates"].items() if a["share"]),
            queried=aliases(m for m, _ in self.reads[self.start_reads:]),
            search_targets=aliases(r.target for r in records if r.kind == "search" and r.due <= tx.now + 20),
            rounds=scope["round"],
            promises=sorted(c["status"] for c in scope["commitments"].values()),
            errors=list(self.errors), readers=aliases(m for m, _ in self.reads),
            starts=sorted(start for _, start in self.reads), searches=sum(r.kind == "search" for r in records),
            votes=sum(len(p["confirmed"]) for p in scope["history"].values()),
            orders=sorted(op["status"] for op in scope["operations"].values()),
            sent=len(self.sim.submissions), checked=len(self.sim.queries),
            original=bool(self.sim.queries) and set(self.sim.queries) == set(self.sim.submissions),
            closed=scope["closed"], settled=getattr(self, "settled", None),
            lease=getattr(self, "lease_epoch", None), renewals=list(self.renewals),
            contenders=list(self.contenders), faults=self.failures,
            status=views.status(scope, tx.now), participants=len(scope["participants"]),
            # 仅本地合成回放的结果观察；线上 Agent 不导入观察器或读取题库答案。
            reason=scope["reason"], todos=sorted([trip["members"][m]["alias"], views.todo(scope, m, tx.now)]
                                                for m in scope["participants"]),
            owner=trip["members"][trip["owner"]]["alias"] if trip["owner"] else None,
            paused=aliases(m for m, p in trip["members"].items() if p["status"] == "PAUSED"),
            granted=aliases(m for m, p in trip["members"].items() if (p["grant"] or {}).get("until", 0) > tx.now),
            completed=aliases(scope["completed"]), active_signed=aliases(active.get("confirmed", [])),
            mandates=sorted(m["revision"] for m in scope["mandates"].values()),
            valid_count=sum(len(ps) for ps in scope["options"].values()),
            prices=sorted(leg["price"] for path in pending.get("paths", []) for leg in path["legs"]),
            intents=len(self.sim.intents), needs_auth=sum(bool(op.get("needs_auth")) for op in scope["operations"].values()),
            search_delay=delays("search"), check_delay=delays(CHECK), verify_delay=delays("verify"),
            reminders=delays("remind"), leased=sum(r.until > tx.now for r in records),
            http=sorted(self.responses), feeds=list(self.feed_sizes), invitations=len(trip["invitations"]),
            due=sorted(r.kind for r in records if r.due <= tx.now and r.until <= tx.now))
        for key in fields:
            if key in {"receipts", "events", "notifications"}:
                table = {"receipts": receipts, "events": events, "notifications": inbox}[key]
                values[key] = tx.conn.scalar(sa.select(sa.func.count()).select_from(table))
            if key == "hard_ok":
                values[key] = self.check_selected(scope)
            self.observed.setdefault(key, []).append(values[key])

    def local_event(self, tx, trip, scope, event):
        """模拟用户操作经过真实领域命令；外部既有票项和历史承诺由脚本单独注入。"""
        match event:
            case ["read", *fields]:
                self.observe(tx, trip, scope, fields)
            case ["solve"]:
                tx.schedule(trip, scope, "solve")
            case ["periodic", actor]:
                # 只触发周期检查，不像用户主动刷新那样重新开启协商。
                tx.schedule(trip, scope, "search", self.ids[actor])
            case ["mandate", actor, changes]:
                m = self.ids[actor]
                commands.update(tx, trip, m, "mandate", self.tid, scope["mandates"][m] | changes, None)
            case ["offer", actor, station, train, dep, arr, seat, price, stock]:
                # 模拟票务侧新增候选。必须由真实查询步骤读回，不能直写 Agent 候选池。
                day, end = scope["date"], scope["destination"]
                key = self.ids[actor], day, station, end
                self.routes.setdefault(key, []).append(dict(train=train, start=station, end=end,
                    seat=seat, price=price, stock=stock, ticket_id=train, run_date=day,
                    departure=f"{day}T{dep}:00+08:00", arrival=f"{day}T{arr}:00+08:00"))
            case ["remember"]:
                # 保留用户打开页面时看到的版本，后续签名请求不会跟随最新草案变化。
                self.remembered = scope["pending"]
            case ["market", actor, train, changes]:
                m = self.ids[actor]
                leg = next(l for (mid, date, _, end), legs in self.routes.items()
                           if (mid, date, end) == (m, scope["date"], scope["destination"])
                           for l in legs if l["train"] == train)
                if not set(changes) <= {"price", "stock"}:
                    raise ValueError("只允许注入模拟票价或余票变化")
                leg.update(changes)
                self.sim.quotes[leg["ticket_id"]] = leg
            case ["search", actor]:
                # 题目注入的是待执行的个人查票分支；不同时唤醒可能抢先被领取的求解任务。
                scope["waiting"][self.ids[actor]] = "正在更新本人候选"
                tx.schedule(trip, scope, "search", self.ids[actor])
            case ["return", data]:
                self.setup(tx, data, trip)
            case ["latest", actor, latest]:
                m = self.ids[actor]
                commands.mandate(tx, trip, scope, m, dict(scope["mandates"][m], latest=latest))
            case ["choose", actor, owner, index]:
                choice = scope["options"][self.ids[owner]][index]
                commands.propose(tx, trip, scope, self.ids[actor],
                                 dict(option_id=choice["id"], base_version=(scope["active"] or {}).get("version", 0),
                                      refresh=False))
            case ["sign", *people]:
                plan = scope["pending"]
                for name in people:
                    commands.decide(tx, trip, scope, self.ids[name], plan["id"],
                                    dict(digest=plan["digest"], decision="CONFIRM"))
            case ["pause" | "resume" | "complete" as action, actor]:
                commands.update(tx, trip, self.ids[actor], action, self.sid, {}, None)
            case ["answer" | "withdraw" | "refuse" as action, actor, beneficiary]:
                c = next(c for c in scope["commitments"].values()
                         if c["beneficiary"] == self.ids[beneficiary] and c["provider"] == self.ids[actor]
                         and (action == "withdraw" or c["status"] == "PENDING"))
                commands.update(tx, trip, self.ids[actor], "answer" if action == "refuse" else action,
                                c["id"], {"accept": action != "refuse"}, None)
            case ["timer", actor]:
                c = next(c for c in scope["commitments"].values() if c["beneficiary"] == self.ids[actor])
                tx.schedule(trip, scope, "expire_promise", c["id"])
            case ["promise", actor, beneficiary, status, start, end]:
                key = actor + beneficiary
                scope["commitments"][key] = {"provider": self.ids[actor], "beneficiary": self.ids[beneficiary],
                    "place": scope["destination"], "from": f"{scope['date']}T{start}:00+08:00",
                    "until": f"{scope['date']}T{end}:00+08:00", "revision": 1, "status": status, "id": key}
            case ["fixed", actor]:
                m = self.ids[actor]
                scope["fixed"][m] = scope["options"][m][0]["legs"]
            case ["prefix", actor, origin, train, dep, arr, run_date]:
                m = self.ids[actor]
                mandate = scope["mandates"][m]
                scope["fixed"][m] = [dict(train=train, start=origin, end=mandate["start"], run_date=run_date,
                    departure=f"{scope['date']}T{dep}:00+08:00", arrival=f"{scope['date']}T{arr}:00+08:00",
                    price=10000, seat="2", stock=0)]
                mandate.update(start=origin, transfer=True)
            case _:
                raise ValueError("未知回放事件")

    async def step(self, event):
        match event:
            case ["mark"]:
                self.start_reads = len(self.reads)
            case ["focus", scope_name]:
                self.sid = self.scopes[scope_name]
            case ["api", *request]:
                await self.request(*request)
            case ["parallel", *requests]:
                # 通过真实 ASGI 边界并发到达。只记录返回码多重集，赢家身份不写进答案。
                await asyncio.gather(*(self.request(*request) for request in requests))
            case ["tick", seconds]:
                self.now += seconds
            case ["restart"]:
                self.store.engine.dispose()
                self.restart()
            case ["enabled", enabled]:
                self.enabled = self.worker.enabled = enabled
            case ["outage", enabled]:
                self.outage = enabled
            case ["fault", actor, error]:
                if error:
                    self.faults[self.ids[actor]] = error
                else:
                    self.faults.pop(self.ids[actor], None)
            case ["compete"]:
                # 两个独立连接池竞争同一 SQLite 文件的到期工作，不依赖进程内互斥。
                rival = Store(self.url, clock=lambda: self.now, lease_seconds=self.lease_seconds)
                try:
                    leases = await asyncio.gather(asyncio.to_thread(self.store.claim, "one"),
                                                  asyncio.to_thread(rival.claim, "two"))
                    claimed = [lease for lease in leases if lease]
                    self.contenders.append(len(claimed))
                    if len({lease.id for lease in claimed}) != len(claimed):
                        raise RuntimeError("同一工作被两个实例领取")
                    await asyncio.gather(*(self.worker.process(lease) for lease in claimed))
                finally:
                    rival.engine.dispose()
            case ["crash-before-commit"]:
                # 注入位置在真实写入之后、事务提交之前，检验工作删除、事件和聚合能否一起回滚。
                lease = self.store.claim("crashed")
                transaction = self.store.transaction

                @contextmanager
                def faulty_transaction():
                    # 只注入本题 Store，不能污染同时运行的其他回放。
                    with transaction() as tx:
                        save = tx.save

                        def die(trip):
                            save(trip)
                            raise _Crash

                        tx.save = die
                        yield tx

                with patch.object(self.store, "transaction", faulty_transaction):
                    try:
                        await self.worker.process(lease)
                    except _Crash:
                        self.failures += 1
            case ["claim-drop"]:
                # 领取后进程立即退出，未进入业务步骤。
                self.old = self.store.claim("dead")
                self.lease_epoch = self.old.epoch
            case ["renew"]:
                self.renewals.append(self.store.renew(self.old))
            case ["check-offline", enabled]:
                self.check_offline = enabled
            case ["run"]:
                # 工作队列可能自动扩搜。不得靠推进墙钟或无界循环等到成功。
                for _ in range(50):
                    lease = self.store.claim("current")
                    if not lease:
                        break
                    self.lease_epoch = lease.epoch
                    if self.check_offline and lease.kind == CHECK:
                        self.failures += 1
                        with patch.object(self.sim, "status", side_effect=TimeoutError):
                            await self.worker.process(lease)
                    else:
                        await self.worker.process(lease)
                else:
                    raise RuntimeError("工作未在预算内收敛")
            case ["hold"]:
                self.old = self.store.claim("previous")
                self.lease_epoch = self.old.epoch
                self.snapshot, now = self.worker.read(self.old)
                self.result = await self.worker.external(self.old, self.snapshot, now)
            case ["finish"]:
                self.settled = self.worker.finish(self.old, self.snapshot, self.result)
            case ["prepare" | "prepare-lost" as action, actor, key]:
                with self.store.transaction() as tx:
                    plan = tx.load(self.tid)["scopes"][self.sid]["active"]
                args = (_subject(actor), self.sid, plan["id"], "sim:" + _subject(actor), key)
                if action == "prepare-lost":
                    prepare = self.sim.prepare

                    def drop(*params):
                        prepare(*params)
                        raise TimeoutError

                    with patch.object(self.sim, "prepare", drop):
                        try:
                            self.execution.prepare(*args)
                        except TimeoutError:
                            self.failures += 1
                else:
                    self.operation = self.operations[actor] = self.execution.prepare(*args)
            case ["select-order", actor]:
                self.operation = self.operations[actor]
            case ["challenge", actor]:
                self.previous_proof = getattr(self, "proof", None)
                self.proof = self.sim.confirm(_subject(actor), self.operation)
            case ["submit" | "old-submit" as action, actor]:
                proof = self.previous_proof if action == "old-submit" else self.proof
                await self.execution.submit(_subject(actor), self.sid, self.operation, proof)
            case ["lost" | "lost-before" | "cancel-lost" as action, actor]:
                send = self.sim.send

                async def drop(*args):
                    if action != "lost-before":
                        await send(*args)
                    self.failures += 1
                    raise TimeoutError

                with patch.object(self.sim, "send", drop):
                    if action == "cancel-lost":
                        await self.execution.cancel(_subject(actor), self.sid, self.operation, self.cancel, "cancel")
                    else:
                        await self.execution.submit(_subject(actor), self.sid, self.operation, self.proof)
            case ["advance", status]:
                self.sim.advance(self.operation, status)
            case ["cancel-proof", actor]:
                self.cancel = self.sim.confirm(_subject(actor), self.operation, cancel_id="cancel")
            case ["cancel", actor]:
                await self.execution.cancel(_subject(actor), self.sid, self.operation, self.cancel, "cancel")
            case _:
                with self.store.transaction() as tx:
                    trip = tx.load(self.tid)
                    self.local_event(tx, trip, trip["scopes"][self.sid], event)
                    tx.save(trip)


async def replay(payload: dict) -> dict:
    """仅按输入驱动，断言由外部评分器独立执行；每个案例均销毁自己的临时库。"""
    with TemporaryDirectory(prefix="trip-replay-") as folder:
        runner = _Replay(folder, payload)
        try:
            runner.seed(payload)
            for event in payload["events"]:
                try:
                    await runner.step(event)
                except Problem as exc:
                    runner.errors.append(exc.status)
            # 未显式观察到的业务拒绝也应使评分失败，避免因事件跳过而误判通过。
            if runner.errors and runner.observed.get("errors", [[]])[-1] != runner.errors:
                runner.observed["unread_errors"] = runner.errors
            if runner.responses and runner.observed.get("http", [[]])[-1] != sorted(runner.responses):
                runner.observed["unread_http"] = sorted(runner.responses)
            return runner.observed
        finally:
            runner.store.engine.dispose()
