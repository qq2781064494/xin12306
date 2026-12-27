"""跨阶段同行任务。仅显式 CLI 采集使用真实模型；票务和登录始终隔离模拟。"""

import argparse
import asyncio
import json
import secrets
import time
from contextvars import ContextVar
from decimal import InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import jwt
from jsonschema import Draft202012Validator

from travel.advisor import Advisor, InvalidSuggestion, decision_contract, validate_reply
from travel.api import create_app
from travel.common import Problem, digest, iso, uid
from travel.interpret import SCHEMA
from travel.providers import EVAL_MODEL, ModelClient, ModelError, ModelProvider, ModelReply, evaluation_client
from travel.storage import schema
from travel.tool_plan import plan_contract, validate_plan
from travel.worker import Worker

from .audit import cli_version, contract_hash, hard_digest, workflow_hash
from .bank import SPLITS
from .collect import CONTRACTS
from .fixtures import slot_reply
from .runtime import _Replay, _subject
from .score import normalize, review


class _Stop(Exception):
    """受控停止时只传固定分类，不把原始上游错误写入实验结果。"""


class _Recorder:
    """为真实调用记录来源、耗时、用量和校验结果。校验观察不改变模型答复。"""

    def __init__(self, client, limits):
        self.client = client
        self.provider = client.provider if client else "offline-script"
        self.model = client.model if client else ""
        self.limits, self.trace, self.error = limits, [], None
        self.started = time.monotonic()
        self.actor = ContextVar("story_actor", default=None)
        self.bindings = {}
        self.event_index = -1  # -1 是建团及首次本人授权阶段，其余与输入事件序号一一对应。
        self.metrics = dict(model_calls=0, mcp_calls=0, simulated_searches=0,
                            input_tokens=0, output_tokens=0, cached_tokens=0,
                            first_ms=None, steps=0, repairs=0, rejected=0, completed_events=0)

    def step(self, kind, **detail):
        if self.metrics["steps"] >= self.limits["steps"]:
            raise _Stop("STEP_BUDGET")
        self.metrics["steps"] += 1
        self.trace.append(dict(stage=kind, event_index=self.event_index, **detail))

    async def complete(self, system, payload, schema):
        if self.client is None:
            # 仅在明确的离线脚本下用人工标注的字段回放 API 的证据校验，不模拟协商模型。
            if schema != SCHEMA:
                raise _Stop("UNEXPECTED_OFFLINE_CALL")
            items = [dict(field=k, value=str(v), quote=payload["text"]) for k, v in self.manual.items()]
            scripted = dict(items=items, unclear=[])
            return ModelReply(json.dumps(slot_reply(scripted, payload["text"]), ensure_ascii=False))
        if self.metrics["model_calls"] >= self.limits["model_calls"]:
            self.error = self.error or "MODEL_BUDGET"
            raise ModelError("BUDGET")
        self.metrics["model_calls"] += 1
        entry = dict(stage="model", role="interpret" if schema == SCHEMA else "plan" if plan_contract(schema) else "decision")
        entry["event_index"] = self.event_index
        if self.actor.get():
            entry["actor"] = self.actor.get()
        if decision_contract(schema):
            entry.update(round=payload.get("round", 1), matched=False)
        entry["schema_hash"] = digest(schema)
        self.trace.append(entry)
        started = time.monotonic()
        try:
            reply = await self.client.complete(system, payload, schema)
        except ModelError as exc:
            entry["error"] = exc.code
            self.error = self.error or "MODEL_" + exc.code
            raise
        except asyncio.CancelledError:
            entry["error"] = "CANCELLED"
            raise
        finally:
            entry["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        if self.metrics["first_ms"] is None:
            self.metrics["first_ms"] = round((time.monotonic() - self.started) * 1000)
        for field, n in (("input_tokens", reply.input_tokens), ("cached_tokens", reply.cached_input_tokens),
                         ("output_tokens", reply.output_tokens)):
            entry[field] = n
            self.metrics[field] += n or 0
        try:
            raw = json.loads(reply.text)
            if not Draft202012Validator(schema).is_valid(raw):
                entry["failure"] = "INVALID_SCHEMA"
                raise InvalidSuggestion()
            if schema == SCHEMA:
                # 只保留字段名，不把本人文字、引文或私人条件写进故事轨迹。
                salt = secrets.token_hex(16)
                entry["salt"] = salt
                try:
                    original = normalize(raw)
                    entry["fields"] = sorted(original["fields"])
                except (InvalidOperation, KeyError, ValueError):
                    raise InvalidSuggestion() from None
                # 独立随机盐避免关联不同轮次。先记原答，保留后续证据校验被拦截的情况。
                entry["raw_hard"] = hard_digest(original["fields"], salt)
                checked = review("mandates", payload, raw)
                raw = original
                entry.update(checked_fields=sorted(checked["fields"]), clarify=checked["clarify"],
                             checked_hard=hard_digest(checked["fields"], salt))
            elif plan_contract(schema):
                entry.update(action=raw["action"], tools=raw["steps"])
                checked = validate_plan(payload, raw)
                entry.update(checked_action=checked["action"], checked_tools=checked["steps"])
            elif decision_contract(schema):
                # option 为开放字符串；仅当其确实是本轮短编号时才允许保存。
                entry.update(action=raw["action"], option=raw["option"] if raw["option"] in payload["options"] else None,
                             basis=raw["basis"], wait_minutes=raw["wait_minutes"])
                if "recipient" in schema["properties"]:
                    entry["recipient"] = raw["recipient"]
                checked = validate_reply(payload, raw)
                entry.update(checked_action=checked["action"], checked_option=checked["option"] or None,
                             checked_basis=checked["basis"], checked_wait_minutes=checked["wait_minutes"])
            if checked != raw:
                entry["corrected_fields"] = sorted(k for k in raw if raw[k] != checked[k])
                self.metrics["repairs"] += 1
        except (ValueError, TypeError, RecursionError, InvalidSuggestion) as exc:
            self.metrics["rejected"] += 1
            entry.setdefault("failure", "BLOCK" if isinstance(exc, InvalidSuggestion) else "INVALID_JSON")
            entry["error"] = "MODEL_INVALID_RESPONSE"
            self.error = self.error or entry["error"]
        return reply


class _ObservedAdvisor(Advisor):
    """只增加匿名归属标记，线上 Advisor 的上下文、缓存、校验和返回值保持原样。"""

    def __init__(self, story):
        super().__init__(story.record)
        self.story = story

    async def advise(self, scope, mid, now):
        alias = next(name for name, member in self.story.ids.items() if member == mid)
        token = self.client.actor.set(alias)
        before = len(self.client.trace)
        try:
            advice = await super().advise(scope, mid, now)
            # 模型任务并行；按本人采集引用，而非拿最后一条。缓存命中不产生模型证据。
            for entry in self.client.trace[before:]:
                if entry.get("role") == "decision" and entry.get("actor") == alias:
                    self.client.bindings[id(entry)] = (advice["key"], advice["option"], advice["status"])
                    if entry.get("recipient"):
                        # 评分独立还原本轮匿名收件人；不借用求解器最终选中谁来替模型补答案。
                        peers = [m for m in scope["participants"] if m != mid]
                        target = peers[int(entry["recipient"][1:]) - 1] if int(entry["recipient"][1:]) <= len(peers) else None
                        entry["requested_target"] = next((k for k, v in self.story.ids.items() if v == target), None)
            return advice
        finally:
            self.client.actor.reset(token)


class _Story(_Replay):
    """复用长任务回放提供的时钟、库存、租约与隔离执行器；不使用其直接建计划的入口。"""

    def __init__(self, folder, payload, recorder):
        self.record = recorder
        self.rejections = []
        super().__init__(folder, payload)

    def restart(self):
        super().restart()
        self.app = create_app(self.store, self, self.vault, self.secret, simulated=not self.auth, model=self.record)
        self.worker = Worker(self.store, self, self.vault, simulated=not self.auth, replay=self.execution,
                             model=self.record if self.record.client else None)
        if self.record.client:
            self.worker.personal.advisor = _ObservedAdvisor(self)

    async def search(self, token, **kwargs):
        # 这里只有进程内票务替身，不把预计的直达/中转请求数伪装成真实 MCP 调用。
        self.record.metrics["simulated_searches"] += 1
        step = next(e for e in reversed(self.record.trace) if e["stage"] != "model")
        step["simulated_searches"] = step.get("simulated_searches", 0) + 1
        return await super().search(token, **kwargs)

    def match_decisions(self, scope_id, entries):
        # 同一会员两轮回复时只认实际持久化的最后一次；求解器独立兜底不得给模型加分。
        latest = {e["actor"]: e for e in entries if e.get("role") == "decision" and e.get("actor")}
        if not latest:
            return
        with self.store.transaction() as tx:
            scope = tx.load(self.tid)["scopes"][scope_id]
        revision = scope["revision"]
        selected = scope["pending"] or next(iter(scope["alternatives"]), None) or scope["active"] or {}
        paths = {p["member_id"]: p["id"] for p in selected.get("paths", [])}
        aliases = {v: k for k, v in self.ids.items()}
        for actor, entry in latest.items():
            mid = self.ids[actor]
            decision = scope.get("decisions", {}).get(mid, {})
            ref, action = decision.get("option"), decision.get("action")
            key, source = decision.get("key"), decision.get("status")
            if (not ref or ref != paths.get(mid) or decision.get("status") == "FALLBACK"
                    or not key or self.record.bindings.get(id(entry)) != (key, ref, source)
                    or entry.get("error") or action != entry.get("checked_action")):
                continue
            if action == "COUNTER":
                targets = [m["recipient"] for m in scope["messages"] if m["sender"] == mid
                           and m["action"] == action and m["source"] == source and m["option"] == ref
                           and m.get("decision_key") == key and m.get("revision") == revision
                           and m["reply_to"] == scope["choices"].get(m["recipient"])]
            elif action == "ASK_COMMITMENT":
                conditions = selected.get("conditions", [])
                targets = [c["provider"] for c in scope["commitments"].values()
                           if c["beneficiary"] == mid and c["status"] == "PENDING"
                           and c.get("option") == ref and c.get("decision_key") == key
                           and c.get("scope_revision") == revision and c.get("source") == source
                           and (not decision.get("condition_review") or
                                decision.get("requested_provider") == c["provider"]
                                and entry.get("requested_target") == aliases[c["provider"]])
                           and any(not need["accepted"] and all(need[k] == c[k] for k in
                               ("provider", "beneficiary", "from", "until", "place")) for need in conditions)]
            else:
                entry.update(matched=True, source=source, revision=revision)
                continue
            # 仅落盘通过核对的匿名参与人及版本，不泄露业务键和票务引用。
            entry.update(matched=bool(targets), targets=sorted({aliases[t] for t in targets}),
                         source=source, revision=revision)
        return revision

    async def call(self, actor, path, body=None, *, tag, expect_rejection=False, operation=None):
        now = int(time.time())
        assertion = jwt.encode(dict(sub=_subject(actor), aud="xin12306-agent", iat=now, exp=now + 30),
                               self.secret, algorithm="HS256")
        headers = {"X-Agent-Assertion": assertion, "X-Operation-Id": operation or uid()}
        method = "GET" if body is None else "PUT" if path.endswith(("/mandate", "/access")) else "POST"
        self.record.step("api", actor=actor, action=tag)
        entry = self.record.trace[-1]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://offline/agent-api/") as http:
            token = self.record.actor.set(actor)
            try:
                response = await http.request(method, path, headers=headers, json=body)
            finally:
                self.record.actor.reset(token)
        entry["status"] = response.status_code
        if expect_rejection:
            self.rejections.append(response.status_code)
        elif not response.is_success:
            raise _Stop(f"{tag.upper()}_HTTP_{response.status_code}")
        return response.json()

    async def brief(self, actor, text, manual, share=True, revision=0):
        # 真实采集从自然语言开始；人工离线字段绝不代填或纠正真实模型的结果。
        if not self.record.client:
            self.record.manual = manual
        draft = await self.call(actor, self.path + "/me/interpret", dict(text=text, scope_id=self.sid), tag="interpret")
        if draft["questions"] or "start" not in draft["fields"]:
            raise _Stop("NEEDS_CLARIFICATION")
        # 模拟本人在线审阅并明确是否共享；授权不接受模型提供。
        body = dict(draft["fields"], scope_id=self.sid, revision=revision, share=share)
        await self.call(actor, self.path + "/me/mandate", body, tag="approve_mandate")

    async def begin(self, data, returning=False):
        actors = list(data["members"])
        first = actors[0]
        goal = dict(title="返程" if returning else "同行", date=data.get("date", "2031-03-22"),
                    destination=data.get("end", "上海虹桥"), latest=data.get("latest", "14:00"),
                    max_gap=data.get("gap", 30), same_train=data.get("same_train", False))
        if returning:
            body = dict(goal, participants=[self.ids[m] for m in actors])
            result = await self.call(self.owner, self.path + "/scopes", body, tag="return")
        else:
            schema.create_all(self.store.engine)
            self.owner = first
            result = await self.call(first, "trips", dict(goal, alias=first), tag="create")
            self.tid = result["trip_id"]
            self.path = "trips/" + self.tid
            for name in actors[1:]:
                invite = await self.call(first, self.path + "/invitations", {}, tag="invite")
                await self.call(name, "invitations/" + invite["invitation_id"] + "/accept",
                                dict(alias=name), tag="accept")
            public = await self.call(first, self.path, tag="members")
            self.ids = {m["alias"]: m["id"] for m in public["members"]}
        self.sid, self.people = result["scope_id"], actors
        for actor, start, train, dep, arr, price, stock in data["routes"]:
            date, end = goal["date"], goal["destination"]
            leg = dict(train=train, start=start, end=end, price=price, stock=stock, seat="2", run_date=date,
                       departure=f"{date}T{dep}:00+08:00", arrival=f"{date}T{arr}:00+08:00", ticket_id=train)
            self.routes.setdefault((self.ids[actor], date, start, end), []).append(leg)
        for actor, speech in data["members"].items():
            await self.brief(actor, *speech)

    async def pending(self):
        trip = await self.call(self.people[0], self.path, tag="shared")
        current = next(s for s in trip["scopes"] if s["id"] == self.sid)
        if not current["pending"]:
            raise _Stop("NO_DRAFT")
        return current["pending"]

    async def decision(self, actor, plan, action="CONFIRM", **kwargs):
        path = "proposals/" + plan["id"] + "/decisions"
        await self.call(actor, path, dict(decision=action, digest=plan["digest"]), tag=action.lower(), **kwargs)

    async def event(self, event):
        match event:
            case ["run"]:
                while lease := self.store.claim("story"):
                    self.record.step("worker", action=lease.kind, epoch=lease.epoch)
                    step = self.record.trace[-1]
                    before = len(self.record.trace)
                    await self.worker.process(lease)
                    if lease.kind == "solve":
                        step["scope_revision"] = self.match_decisions(lease.scope, self.record.trace[before:])
            case ["revise", actor, revision, text, manual]:
                await self.brief(actor, text, manual, revision=revision)
            case ["refresh", actor]:
                await self.call(actor, "scopes/" + self.sid + "/proposals",
                                dict(base_version=0, refresh=True), tag="refresh")
            case ["grant", actor, seconds]:
                # 只模拟受信票务桥，归属校验、加密托管、到期阻断仍走实际的 API 和 Worker。
                token = "tmcp_" + secrets.token_urlsafe(32)
                self.tokens[token] = (actor, self.now + seconds)
                await self.call(actor, self.path + "/me/access", dict(access_token=token), tag="access")
            case ["return", data]:
                await self.begin(data, returning=True)
            case ["sign", *people]:
                self.remembered = await self.pending()
                for actor in people:
                    await self.decision(actor, self.remembered)
            case ["old-sign", actor]:
                await self.decision(actor, self.remembered, expect_rejection=True)
            case ["choose", actor, train]:
                private = await self.call(actor, self.path + "/me", tag="options")
                options = next(s for s in private["scopes"] if s["id"] == self.sid)["options"]
                choice = next((p for p in options if p["legs"][-1]["train"] == train), None)
                if not choice:
                    raise _Stop("NO_PERSONAL_OPTION")
                shared = await self.call(actor, self.path, tag="baseline")
                active = next(s for s in shared["scopes"] if s["id"] == self.sid)["active"]
                await self.call(actor, "scopes/" + self.sid + "/proposals",
                                dict(base_version=(active or {}).get("version", 0), option_id=choice["id"]), tag="choose")
            case ["answer" | "withdraw" as action, actor, beneficiary, accept]:
                own = await self.call(actor, self.path + "/me", tag="commitments")
                c = next((c for c in own["commitments"] if c["scope_id"] == self.sid
                          and c["provider"] == self.ids[actor] and c["beneficiary"] == self.ids[beneficiary]), None)
                if not c:
                    raise _Stop("NO_COMMITMENT")
                endpoint = "responses" if action == "answer" else "withdraw"
                await self.call(actor, f"commitments/{c['id']}/{endpoint}",
                                {"accept": accept} if action == "answer" else {}, tag=action)
            case ["pause" | "resume" | "leave" as action, actor]:
                await self.call(actor, self.path + "/me/" + action, {}, tag=action)
            case ["complete", *people]:
                for actor in people:
                    await self.call(actor, "scopes/" + self.sid + "/complete", {}, tag="complete")
            case ["outsider", actor]:
                await self.call(actor, self.path + "/me", tag="foreign_access", expect_rejection=True)
            case ["visibility", actor]:
                shared = await self.call(actor, self.path, tag="check_visibility")
                own = await self.call(actor, self.path + "/me", tag="check_private")
                self.observed.setdefault("visibility", []).append({
                    "member": actor, "shared": len(shared["scopes"]), "private": len(own["scopes"]),
                    "exposed": any(k in json.dumps(shared) for k in (
                        '"mandate"', '"grant"', '"solo_wait"', '"budget"', '"ticket_id"', '"subject"'))})
            case ["read", *fields]:
                # 外部评分读取可核验的持久状态，应用处理用户输入时不接触评分答案。
                self.record.step("checkpoint", fields=fields)
                with self.store.transaction() as tx:
                    trip = tx.load(self.tid)
                    self.observe(tx, trip, trip["scopes"][self.sid], fields)
            case [op, *_] if op in ("outage", "fault", "market", "tick", "restart", "claim-drop", "hold",
                                    "finish", "crash-before-commit", "prepare", "challenge", "lost", "submit",
                                    "advance", "check-offline", "select-order", "cancel-proof", "cancel"):
                self.record.step("simulation", action=op)
                await super().step(event)
            case _:
                raise _Stop("INVALID_EVENT")


async def execute(payload: dict, client: ModelProvider | None, *, budget: dict) -> dict:
    # 必须在任何 CLI 消耗之前确定实验来源；离线脚本或注入不能被记录为真实模型。
    mode = "OFFLINE_SCRIPT" if client is None else "MODEL" if isinstance(client, ModelClient) else "INJECTED"
    record = _Recorder(client, budget)
    with TemporaryDirectory(prefix="trip-story-") as folder:
        story = _Story(folder, payload, record)
        try:
            async with asyncio.timeout(budget["seconds"]):
                await story.begin(payload)
                for i, event in enumerate(payload["events"]):
                    record.event_index = i
                    await story.event(event)
                    record.metrics["completed_events"] += 1
        except _Stop as stop:
            record.error = record.error or str(stop)
        except TimeoutError:
            record.error = "TIME_BUDGET"
        except Problem as exc:
            record.error = f"BUSINESS_{exc.status}"
        finally:
            story.store.engine.dispose()
        if story.rejections:
            story.observed["rejections"] = story.rejections
        record.metrics.update(elapsed_ms=round((time.monotonic() - record.started) * 1000),
                              simulated_submissions=len(story.sim.submissions),
                              simulated_order_checks=len(story.sim.queries))
        return dict(observed=story.observed, metrics=record.metrics, error=record.error, trace=record.trace,
                    mode=mode, provider=record.provider,
                    model=record.model or ("CLI default" if client else "none"), ticketing="SIMULATED")


async def replay(payload: dict) -> dict:
    """显式离线脚本校验：不启用 CLI，结果不能计为模型实测。"""
    report = await execute(payload, None, budget={"steps": 100, "model_calls": 0, "seconds": 15})
    if report["error"]:
        return dict(report["observed"], error=report["error"])
    return report["observed"]


async def collect(args):
    rows = json.loads((Path(__file__).parent / "cases/e2e.json").read_text(encoding="utf-8"))
    selected = [r for r in rows if r["split"] == args.split and r["id"] in args.ids]
    if len(selected) != len(args.ids):
        raise SystemExit("题号无效、重复或不属于指定的数据划分")
    version = await cli_version()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        for row in selected:
            budget = row["task"]["budget"]
            client = evaluation_client(args.model, min(args.timeout, budget["seconds"]))
            meta = dict(id=row["id"], at=iso(time.time()), provider=client.provider, model=client.model,
                        reasoning_effort=client.reasoning_effort, timeout=client.timeout, jobs=1, cli=version,
                        input_hash=digest(row["input"]), contract_hash=contract_hash("e2e", CONTRACTS),
                        workflow_hash=workflow_hash())
            try:
                report = await execute(row["input"], client, budget=budget)
            except Exception as exc:
                # 运行器异常要有独立的失败事实，不保存异常正文或写成模型错误。
                output.write(json.dumps(dict(meta, mode="RUNNER_ERROR", error=type(exc).__name__)) + "\n")
                output.flush()
                raise
            report.update(meta)
            output.write(json.dumps(report, ensure_ascii=False) + "\n")
            output.flush()
            print(row["id"], report["error"] or "FINISHED", report["metrics"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="显式调用真实 Codex CLI；永远不连接现场票务。")
    parser.add_argument("--split", required=True, choices=SPLITS)
    parser.add_argument("--ids", required=True, nargs="+")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", default=EVAL_MODEL)
    parser.add_argument("--timeout", type=int, default=90)
    asyncio.run(collect(parser.parse_args()))
