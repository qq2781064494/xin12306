"""同行用户端 API。仅信任网关短时断言，成员身份永不接受请求体赋值。"""

import asyncio
from contextlib import asynccontextmanager
import re
from datetime import date as Date
from typing import Annotated, Literal

import jwt
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import commands, feedback as learning, live as deployment, views
from .budget import metered
from .common import Problem, require
from .interpret import interpret
from .model_config import model_info
from .prompt_runtime import PromptChoice
from .references import lookup
from .replanning import closed
from .mcp_clients import ToolError

Time = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Station = Annotated[str, Field(min_length=1, max_length=20)]
Ref = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
Token = Annotated[str, Field(pattern="^tmcp_[A-Za-z0-9_-]{43}$")]
Hash = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]
Alias = Annotated[str, Field(min_length=1, max_length=20)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Goal(Body):
    title: str = Field(min_length=1, max_length=50)
    destination: Station
    date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    latest: Time = "23:59"
    max_gap: int = Field(30, ge=0, le=1440)
    same_train: bool = False

    @field_validator("date")
    @classmethod
    def real_date(cls, value):
        Date.fromisoformat(value)
        return value


class Create(Goal):
    alias: Alias


class Join(Body):
    alias: Alias


class Scope(Goal):
    participants: list[Ref] = Field(min_length=2, max_length=5)


class Access(Body):
    access_token: Token = Field(repr=False)


class BookingAccess(Access):
    read_only: bool = False


class MandateFeedback(Body):
    # 仅接受草稿引用、本人操作类型及字段名；最终值从成功保存的领域对象读取。
    sources: dict[Annotated[str, Field(pattern="^[a-z_]{1,24}$")], Ref] = Field(max_length=10)
    applied: list[Annotated[str, Field(pattern="^[a-z_]{1,24}$")]] = Field(max_length=10)
    latest_draft_id: Ref | None = None
    reason: Literal["misunderstood", "changed_mind", "new_condition", "unspecified"] = "unspecified"
    rating: Literal["good", "bad"] | None = None


class Mandate(Body):
    scope_id: Ref
    revision: int = Field(ge=0)
    start: Station
    seat_type: Literal["1", "2", "3", "4", "5"] = "2"
    earliest: Time = "00:00"
    latest: Time = "23:59"
    # 0是本人不接受任何需付款候选的上限；不据此认定免票资格或签发购买授权。
    budget: int | None = Field(None, ge=0, le=10000000)
    solo_wait: int = Field(30, ge=0, le=1440)
    accompanied_wait: int = Field(30, ge=0, le=1440)
    transfer: bool = False
    min_transfer: int = Field(30, ge=5, le=720)
    share: bool = False
    prefer_late: bool = False
    access_token: Token | None = Field(None, repr=False)
    feedback: MandateFeedback | None = Field(None, repr=False)


class Proposal(Body):
    option_id: Hash | None = None
    base_version: int = Field(ge=0)
    refresh: bool = False


class Decision(Body):
    digest: Hash
    decision: Literal["CONFIRM", "DECLINE"]


class Reply(Body):
    accept: bool


class Interpretation(Body):
    scope_id: Ref
    text: str = Field(min_length=1, max_length=500, repr=False)


class ReferenceRequest(Body):
    scope_id: Ref
    kind: Literal["memory", "rule"]
    target: str = Field(min_length=1, max_length=100)
    query: str = Field(min_length=1, max_length=500, repr=False)
    credential: str = Field(min_length=1, max_length=300, repr=False)
    allow_model: bool = False


class BookingRequest(Body):
    plan_id: Ref
    slot: int = Field(ge=0, le=1)


class Prepare(Body):
    passenger_ref: str | None = Field(None, min_length=1, max_length=2048, repr=False)


class Confirmation(Body):
    confirmation_ref: str = Field(pattern=r"^bcf_[A-Za-z0-9_-]{43}$", repr=False)
    version: int = Field(ge=1)


def create_app(store, tickets, vault, assertion_secret, *, simulated=False, enabled=True, model=None,
               memo=None, knowledge=None, booking=None, feedback=None, prompt_runtime=None,
               live=None, entry="member", daily=False):
    if len(assertion_secret.encode()) < 32:
        raise ValueError("请配置独立的 Agent 网关签名密钥")
    if entry not in ("member", "standalone"):
        raise ValueError("仅支持会员网关或独立入口")
    # 正式私人提取与其他功能的模型隔离；模拟票务不代表演示反馈，来源由服务启动配置确定。
    if daily and (simulated or any(x is not None for x in (tickets, vault, booking, feedback, prompt_runtime))):
        raise ValueError("本机规划不装载模拟身份、票务执行器或演示凭据")
    if live is not None:
        if feedback or prompt_runtime or not isinstance(live, deployment.LiveBinding):
            raise ValueError("正式绑定不能混用其他反馈凭据或提示清单")
        feedback, prompt_runtime = live.feedback, live.runtime
    extractor = live.model if live else model

    @asynccontextmanager
    async def lifespan(_):
        async with deployment.running(store, live) if live else learning.sender(store, feedback):
            yield

    app = FastAPI(title="同行计划", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    model_slots = asyncio.Semaphore(2)
    sources = {"memory": memo, "rule": knowledge}
    if booking and simulated:
        raise ValueError("模拟会员入口不允许装载票务执行器")
    if prompt_runtime and not live:
        if not simulated:
            raise ValueError("提示灰度只可用于独立演示环境")
        prompt_runtime.verify_config(feedback)

    @app.middleware("http")
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # 默认 422 会回显用户输入，授权令牌等值不得出现于错误正文。
        return JSONResponse({"detail": "请检查请求字段、参数范围及操作号"}, status_code=422)

    def subject(request: Request):
        headers = request.headers.getlist("x-agent-assertion")
        try:
            if len(headers) != 1:
                raise ValueError()
            claims = jwt.decode(headers[0], assertion_secret, algorithms=["HS256"], audience="xin12306-agent",
                                options={"require": ["sub", "iat", "exp", "aud"]})
            if (not re.fullmatch(r"[1-9][0-9]{0,18}", claims["sub"]) or
                    not 0 < claims["exp"] - claims["iat"] <= 60):
                raise ValueError()
            return claims["sub"]
        except (jwt.InvalidTokenError, ValueError, TypeError):
            raise Problem("登录身份已失效", 401) from None

    def identity(user=Depends(subject), x_operation_id: str = Header(pattern="^[A-Za-z0-9_-]{8,64}$")):
        return user, x_operation_id

    def channel(request):
        # 网关已保留浏览器 Origin。它仅归因入口，不能代替网关断言、成员校验、幂等键或任务分桶。
        if daily:
            return "standalone" if request.headers.getlist("origin") == ["http://127.0.0.1:18028"] else "member"
        return entry

    def request_payload(body):
        # 保留历史客户端操作指纹，新字段未提供时不因升级而改变收据。
        return body.model_dump(exclude={"feedback"} if getattr(body, "feedback", None) is None else set())

    def write(identity, action, resource, body, grant=None, access_revision=None, via=None):
        user, op = identity
        if not enabled and action not in ("pause", "leave", "withdraw"):
            raise Problem("新协商已暂停", 503)
        payload = request_payload(body)
        def apply(tx):
            tx.local_planning = daily
            content = body.model_dump(exclude={"access_token", "feedback"})
            if action == "create":
                return commands.create(tx, user, content)
            trip = tx.load(resource)
            if action == "accept":
                result = commands.accept(tx, trip, resource, user, content["alias"])
            else:
                if action in ("scope", "invite", "mandate", "access", "pause", "resume", "leave"):
                    require(resource == trip["id"])
                mid = commands.member(trip, user)
                if access_revision is not None:
                    require(trip["members"][mid]["revision"] == access_revision,
                            "成员授权已变化，请重新核实", 409)
                if action in ("mandate", "propose", "complete"):
                    require(content.get("scope_id", resource) in trip["scopes"])
                # 本次同时授权可能递增成员修订，须在领域写入前记住草稿所属的修订。
                member_revision = trip["members"][mid]["revision"]
                result = commands.update(tx, trip, mid, action, resource, content, grant)
                if action == "mandate" and feedback and body.feedback:
                    owner = learning.identity(feedback, user, resource, body.scope_id, (member_revision, body.revision))
                    learning.record_saved(tx, feedback, owner, body.feedback, content, entry=via if live else None)
            tx.save(trip)
            return result
        return store.command(user, op, [action, resource, payload], apply)

    async def register(tid, body, auth, action, via=None):
        grant = None
        revision = None
        if body.access_token:
            require(not daily, "本机规划不接收票务授权", 403)
            # 不在确认成员资格前向外部发送任何委托；等待认证桥期间的撤权也不能被覆盖。
            require(not simulated, "模拟模式不接收票务凭据", 403)
            require(enabled, "新协商已暂停", 503)
            def preflight():
                with store.transaction() as tx:
                    trip = tx.load(tid)
                    require(tid == trip["id"])
                    mid = commands.member(trip, auth[0])
                    person = trip["members"][mid]
                    require(person["status"] == "ACTIVE", "本人参与已暂停", 403)
                    if action == "mandate":
                        scope = trip["scopes"].get(body.scope_id)
                        require(scope and mid in scope["participants"])
                        require(not closed(scope, tx.now), "议题已结束或过期", 409)
                    previous = tx.receipt(auth[0], auth[1], [action, tid, request_payload(body)])
                    return person["revision"], previous
            revision, previous = await asyncio.to_thread(preflight)
            if previous is not None:
                return previous
            try:
                expiry = await tickets.validate_access(body.access_token, auth[0])
            except ToolError as exc:
                raise Problem("票务委托无效或暂不可核验", 403 if exc.code == "AUTH" else 503) from None
            grant = vault.seal(tid, auth[0], body.access_token, expiry)
        return await asyncio.to_thread(write, auth, action, tid, body, grant, revision, via)

    @app.get("/agent-api/trips")
    def mine(user=Depends(subject)):
        with store.transaction() as tx:
            return views.list_trips(tx, user)

    def read(user, tid, kind, after=0):
        with store.transaction() as tx:
            trip = tx.load(tid)
            require(tid == trip["id"])
            mid = commands.member(trip, user)
            if kind == "events":
                return views.feed(tx, trip, mid, after)
            if kind == "private":
                view = views.private(trip, mid, tx.now, simulated)
                if live:
                    view["mandate_model"] = model_info(extractor if enabled else None)
                if daily:
                    view.update(mode="LOCAL_PLANNING", has_access=False)
                    for item in view["scopes"]:
                        if item["mandate"] and not closed(trip["scopes"][item["id"]], tx.now):
                            item["todo"] = "已保存私人委托，可随时修改"
                if booking and booking.enabled:
                    view["mode"] = "BOOKING"
                return view | {
                    "model": model_info(model), "context": {k: v is not None for k, v in sources.items()}}
            return views.shared(tx, trip, mid)

    @app.get("/agent-api/trips/{tid}")
    def shared(tid: Ref, user=Depends(subject)):
        return read(user, tid, "shared")

    @app.get("/agent-api/trips/{tid}/me")
    def private(tid: Ref, user=Depends(subject)):
        return read(user, tid, "private")

    @app.get("/agent-api/trips/{tid}/events")
    def timeline(tid: Ref, after: int = Query(0, ge=0), user=Depends(subject)):
        return read(user, tid, "events", after)

    @app.post("/agent-api/trips")
    def create(body: Create, auth=Depends(identity)):
        return write(auth, "create", None, body)

    @app.post("/agent-api/trips/{tid}/invitations")
    def invite(tid: Ref, body: Body, auth=Depends(identity)):
        return write(auth, "invite", tid, body)

    @app.post("/agent-api/invitations/{invite}/accept")
    def accept(invite: Ref, body: Join, auth=Depends(identity)):
        return write(auth, "accept", invite, body)

    @app.post("/agent-api/trips/{tid}/scopes")
    def scope(tid: Ref, body: Scope, auth=Depends(identity)):
        return write(auth, "scope", tid, body)

    @app.put("/agent-api/trips/{tid}/me/access")
    async def access(tid: Ref, body: Access, auth=Depends(identity)):
        return await register(tid, body, auth, "access")

    @app.put("/agent-api/trips/{tid}/me/mandate")
    async def mandate(tid: Ref, body: Mandate, request: Request, auth=Depends(identity)):
        return await register(tid, body, auth, "mandate", channel(request))

    @app.post("/agent-api/trips/{tid}/me/interpret")
    async def draft(tid: Ref, body: Interpretation, request: Request, auth=Depends(identity)):
        require(extractor and enabled, "当前未启用模型，请手动填写委托", 503)
        user, op = auth
        def authorize(tx):
            trip = tx.load(tid)
            require(trip["id"] == tid and body.scope_id in trip["scopes"])
            mid = commands.member(trip, user)
            person, scope = trip["members"][mid], trip["scopes"][body.scope_id]
            require(mid in scope["participants"])
            require(person["status"] == "ACTIVE" and not closed(scope, tx.now), "本人参与已暂停或结束", 409)
            return person["revision"], scope["mandates"].get(mid, {}).get("revision", 0)

        # 先查本人及幂等收据，不因慢模型阻塞其他成员；收据仅保留结构化建议和请求摘要。
        payload = ["interpret", tid, body.model_dump()]
        def preflight():
            with store.transaction() as tx:
                revision = authorize(tx)
                return revision, tx.receipt(user, op, payload)
        revision, previous = await asyncio.to_thread(preflight)
        if previous:
            return previous
        if model_slots.locked():
            raise Problem("模型正忙，请稍后再试", 503)
        trace = {} if feedback else None
        owner = learning.identity(feedback, user, tid, body.scope_id, revision) if feedback else None
        async with model_slots:
            # 注册新操作后按业务修订分流；重试命中旧收据时不会拉取新包或重调模型。
            choice = await prompt_runtime.choose(owner["task_id"], extractor) if prompt_runtime else PromptChoice()
            with metered(model_limit=1, mcp_limit=0, seconds=110):
                if live:
                    outcome = await deployment.extract(extractor, body.text, trace, choice)
                else:
                    outcome = await interpret(extractor, body.text, trace=trace, prompt=choice.prompt)
        def capture(tx):
            return learning.record_output(tx, feedback, owner, op, extractor, outcome, body.text, trace, choice,
                                          entry=channel(request) if live else None)
        if outcome.value is None:
            if feedback:
                def failed():
                    with store.transaction() as tx:
                        if authorize(tx) == revision:
                            capture(tx)
                await asyncio.to_thread(failed)
            issue = outcome.attempts[-1]["error"]
            if issue.isascii():
                raise Problem("模型暂不可用，仍可手动填写委托", 503)
            raise Problem("无法核实提取的条件，请明确时间和金额或手动填写", 422)
        def finish(tx):
            require(authorize(tx) == revision, "委托已经改变，请重新核对", 409)
            result = dict(outcome.value, status=outcome.status, model=extractor.model)
            if feedback:
                result["draft_id"] = capture(tx)
            return result
        return await asyncio.to_thread(store.command, user, op, payload, finish)

    @app.post("/agent-api/trips/{tid}/me/context")
    async def reference(tid: Ref, body: ReferenceRequest, auth=Depends(identity)):
        client = sources[body.kind]
        require(client and enabled, "该资料来源暂未启用", 503)
        user, _ = auth

        def authorize():
            with store.transaction() as tx:
                trip = tx.load(tid)
                require(trip["id"] == tid)
                mid = commands.member(trip, user)
                scope = trip["scopes"].get(body.scope_id)
                require(scope and mid in scope["participants"])
                person = trip["members"][mid]
                require(person["status"] == "ACTIVE" and not closed(scope, tx.now), "本人参与已暂停或结束", 409)
                return person["revision"], scope["mandates"].get(mid, {})

        # 临时只读结果不写任务库或操作收据，重读时必须再次核对来源权限。
        before = await asyncio.to_thread(authorize)
        async def recheck():
            require(await asyncio.to_thread(authorize) == before, "委托已改变，请重新核对", 409)

        if model_slots.locked():
            raise Problem("服务繁忙，请稍后再试", 503)
        try:
            async with model_slots:
                with metered(model_limit=1, mcp_limit=2, seconds=110):
                    result = await lookup(client, kind=body.kind, subject=user, target=body.target,
                                          credential=body.credential, query=body.query, current=before[1],
                                          model=model if body.allow_model else None, before_model=recheck)
        except ToolError as exc:
            raise Problem("本人资料未获授权或暂时无法核实", 403 if exc.code == "AUTH" else 503) from None
        await recheck()
        return result

    @app.post("/agent-api/trips/{tid}/me/{action}")
    def participation(tid: Ref, action: Literal["pause", "resume", "leave"], body: Body, auth=Depends(identity)):
        return write(auth, action, tid, body)

    @app.post("/agent-api/scopes/{sid}/proposals")
    def propose(sid: Ref, body: Proposal, auth=Depends(identity)):
        require(not daily, "本机规划不执行查票或车次提议", 403)
        require(body.refresh != bool(body.option_id), "请选择一个候选或重新查询", 422)
        return write(auth, "propose", sid, body)

    @app.post("/agent-api/proposals/{pid}/decisions")
    def decide(pid: Ref, body: Decision, auth=Depends(identity)):
        return write(auth, "decide", pid, body)

    @app.post("/agent-api/commitments/{cid}/responses")
    def answer(cid: Ref, body: Reply, auth=Depends(identity)):
        return write(auth, "answer", cid, body)

    @app.post("/agent-api/commitments/{cid}/withdraw")
    def withdraw(cid: Ref, body: Body, auth=Depends(identity)):
        return write(auth, "withdraw", cid, body)

    @app.post("/agent-api/scopes/{sid}/complete")
    def complete(sid: Ref, body: Body, auth=Depends(identity)):
        return write(auth, "complete", sid, body)

    # 未启用写操作时保留原单查询、续权和核对。演示环境完全不注册这些路由。
    if booking:
        @app.get("/agent-api/booking-intents/{oid}")
        def progress(oid: Ref, user=Depends(subject)):
            return booking.get(user, oid)

        @app.put("/agent-api/booking-intents/{oid}/access")
        async def grant(oid: Ref, body: BookingAccess, auth=Depends(identity)):
            return await booking.authorize(auth, oid, body.access_token, follow_only=body.read_only)

        @app.post("/agent-api/booking-intents/{oid}/reconcile")
        def reconcile(oid: Ref, body: Body, auth=Depends(identity)):
            return booking.reconcile(auth, oid)

        if booking.enabled:
            @app.post("/agent-api/scopes/{sid}/booking-intents")
            def intent(sid: Ref, body: BookingRequest, auth=Depends(identity)):
                return booking.open(auth, sid, body.plan_id, body.slot)

            @app.post("/agent-api/booking-intents/{oid}/prepare")
            async def prepare(oid: Ref, body: Prepare, auth=Depends(identity)):
                return await booking.send(auth, oid, passenger=body.passenger_ref)

            @app.post("/agent-api/booking-intents/{oid}/confirm")
            async def confirm(oid: Ref, body: Confirmation, auth=Depends(identity)):
                return await booking.send(auth, oid, proof=body.confirmation_ref, version=body.version)

            @app.post("/agent-api/booking-intents/{oid}/cancel-queue")
            def cancel(oid: Ref, body: Body, auth=Depends(identity)):
                return booking.open(auth, oid)

    return app
