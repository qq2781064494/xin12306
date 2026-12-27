"""P5：真实 Agent API 和两套本地 MCP，全部使用临时、合成的私有资料。"""

import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager, ExitStack, nullcontext
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path
import secrets
import signal
import socket
import sys
import tempfile
import time
from types import SimpleNamespace

import httpx
import jwt
import sqlalchemy as sa
from sqlalchemy.orm import Session
from fastapi import FastAPI
import uvicorn

# 只有测试夹具在同一解释器装配三个应用。正式 Agent 仍只通过协议访问两套资料服务。
AI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AI / "agents"))
from travel.__main__ import migrate
from travel.api import create_app
from travel.budget import current_budget
from travel.common import epoch, uid
from travel.mcp_clients import KnowledgeClient, MemoClient
from travel.providers import EVAL_EFFORT, EVAL_MODEL, ModelError, evaluation_client
from travel.references import GUIDE, SCHEMA
from travel.storage import Store, schema

MEMORY = "席别偏好：我平时坐火车都优先选二等座。"
RULE = "青禾接驳集合点设在东侧三号门。"
QUESTIONS = {"memory": "席别偏好", "rule": "青禾接驳集合点"}
TARGET = {"memory": "trip-history", "rule": "shuttle"}


class Failure(Exception):
    """只接收本文件的固定判分标签，不回显上游异常或请求。"""


def check(ok, label):
    if not ok:
        raise Failure(label)


class GrantCache:
    """只替换 MemberGrants 的 Redis 存储；授予、到期、逐请求验权和撤销走 Memo 实现。"""

    def __init__(self):
        self.values = {}

    def set(self, key, value, *, ex, nx):
        if nx and key in self.values:
            return False
        self.values[key] = (value, time.monotonic() + ex)
        return True

    def get(self, key):
        value, until = self.values.get(key, (None, 0))
        return value if until > time.monotonic() else None

    def delete(self, key):
        self.values.pop(key, None)


def memo_source(root, cleanup, members=("101", "202"), memory=MEMORY):
    # Memo 导入数据库模型时会构造默认引擎；必须先选定公开的测试配置，不能隐式读取 Nacos。
    from xin_config import configure
    configure("memo", fixture=AI.parent / "config/fixtures/memo.yaml")
    from app.adapters.member_mcp import MemberGrants, create_member_app
    from app.db.models.memory import Memory
    from app.ops.service import MemoOpsService

    engine = sa.create_engine("sqlite:///" + str(root / "memo.db"), hide_parameters=True)
    cleanup.callback(engine.dispose)
    Memory.__table__.create(engine)
    # 完整项目联调使用实际临时会员号；默认仍是本脚本的两位独立合成会员。
    check(len(members) == 2 and members[0] != members[1], "MEMBER_FIXTURE")
    a, b = members
    with Session(engine) as db:
        rows = [(a, TARGET["memory"], memory, "active"),
                (b, TARGET["memory"], "席别偏好：乙的私人记录，硬卧。", "active"),
                (a, "another", "席别偏好：不同会话，硬座。", "active"),
                (a, None, "席别偏好：个人全局，软卧。", "active"),
                (a, TARGET["memory"], "席别偏好：已被取代的旧偏好。", "superseded")]
        for i, (member, session, content, state) in enumerate(rows, 1):
            db.add(Memory(id=i, user_id=member, session_id=session, memory_type="preference",
                          content=content, status=state, source_refs={"private": "not-for-agent"}))
        db.commit()

    @asynccontextmanager
    async def sessions():
        # 与 Memo 的会员 MCP 互通测试相同：SQLite 实际执行 MemoOpsService 生成的 SQL。
        with Session(engine) as db:
            async def execute(statement):
                return db.execute(statement)
            yield SimpleNamespace(execute=execute)

    ops = MemoOpsService(memo_service=SimpleNamespace(_session_factory=sessions, kernel=None))
    grants = MemberGrants(GrantCache())
    issued = {who: grants.issue(who, TARGET["memory"]) for who in members}
    return create_member_app(grants, ops), issued, grants


def kb_source(root, cleanup, members=("101", "202")):
    from kb_access import AccessStore
    from kb_document_icm import prepare, check_draft
    from kb_document_runtime import DOCUMENT_CACHE
    from kb_document_search import publish_demo
    from kb_documents import library
    from kb_http_access import install_access
    from kb_mcp_transport import install_mcp

    cleanup.callback(DOCUMENT_CACHE.clear, root)
    access = AccessStore(root)
    space = TARGET["rule"]
    tokens = {}
    versions = {}
    # 同空间两份私有文档；甲的版本二取代旧版本。测试发布只写临时根目录。
    with library(root, space, create=True) as catalog:
        for who, principal, texts in ((members[0], "alice", ["青禾接驳集合点设在旧西门。", RULE]),
                                      (members[1], "bob", ["青禾接驳集合点设在乙的专用区域。"])):
            access.create_principal(principal, member_id=who)
            access.grant_space(principal, space, "write")
            token = access.issue(principal, lifetime=600)
            tokens[who] = token
            doc_id = None
            for text in texts:
                source = catalog.upload(principal + ".md", BytesIO(("# 临时接驳\n\n" + text).encode()), doc_id)
                if doc_id is None:
                    doc_id = source["document_id"]
                    access.register_document(access.authenticate(token["token"]), space, doc_id)
                run = prepare(catalog, source["id"], document_ids={doc_id})
                check_draft(catalog, run["run_id"])
                release = publish_demo(catalog, run["run_id"])["release_id"]
                versions[who] = (doc_id, source["id"])
            access.grant_space(principal, space, "read")
    with library(root, "empty", create=True):
        access.grant_space("alice", "empty", "read")

    @asynccontextmanager
    async def lifespan(app):
        async with app.state.mcp_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)
    install_access(app, access)
    install_mcp(app, access)
    return app, tokens, access, versions, release


@asynccontextmanager
async def serve(app, port=0):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="on",
                                               timeout_graceful_shutdown=2))
        # 两个临时 Web 服务共享事件循环；退出信号由实验入口统一处理，以便回收 CLI 和写出失败记录。
        server.capture_signals = nullcontext
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    check(not task.done(), "MCP_START")
                    await asyncio.sleep(.01)
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)


class LimitedModel:
    """每个来源仅一次。校验全量请求等于合成数据，拒绝意外携带其他会员或凭据的上下文。"""

    def __init__(self, calls):
        self.client = evaluation_client()
        self.provider, self.model = self.client.provider, self.client.model
        self.calls = calls
        self.allowed = {}

    async def complete(self, system, payload, schema):
        kind = payload["kind"]
        if kind not in self.allowed or system != GUIDE or schema != SCHEMA or payload != self.allowed[kind]:
            raise ModelError("UNSAFE_INPUT")
        if kind in self.calls or len(self.calls) >= 2:
            raise ModelError("BUDGET")
        started = time.monotonic()
        # 先占预算再调用；超时或无效输出同样计数，不重试。
        trace = self.calls[kind] = {"status": "STARTED"}
        try:
            reply = await self.client.complete(system, payload, schema)
            trace.update(status="REPLIED", input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                         cached_tokens=reply.cached_input_tokens)
            return reply
        except ModelError as exc:
            trace["status"] = exc.code if exc.code in ("AUTH", "TIMEOUT", "CONFIG", "RATE_LIMIT",
                "UNAVAILABLE", "INVALID_RESPONSE", "BAD_REQUEST", "TOOL_CALL", "BUDGET") else "MODEL_ERROR"
            raise
        finally:
            trace["elapsed_ms"] = round(1000 * (time.monotonic() - started))


class Observed:
    """观察 API 已建立的真实 MCP 请求预算，不触及凭据和工具正文。"""

    def __init__(self, client, counters):
        self.client, self.counters = client, counters

    async def record(self, call):
        try:
            return await call
        finally:
            budget = current_budget()
            self.counters.update(budget.tools)
            self.counters.update({k: getattr(budget, k) for k in
                ("schema_checks", "schema_rejected", "tool_errors", "tool_timeouts")})

    async def search(self, *args, **kwargs):
        return await self.record(self.client.search(*args, **kwargs))

    async def ask(self, *args, **kwargs):
        return await self.record(self.client.ask(*args, **kwargs))


def snapshot(store):
    # 整库内容只在内存比较。含任务、收据、动态与站内信；报告不包含行内容或标识。
    with store.transaction() as tx:
        return {table.name: tx.conn.execute(sa.select(table).order_by(*table.primary_key.columns)).all()
                for table in schema.sorted_tables}


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()[:12]


class Scenario:
    def __init__(self, http, secret, grants, credentials, store, model, report):
        self.http, self.secret, self.store = http, secret, store
        self.model, self.report = model, report
        self.tokens = {k: {"memory": grants[k]["accessToken"], "rule": credentials[k]["token"]}
                       for k in ("101", "202")}

    async def request(self, who, path, body=None, *, method="POST", expected=200):
        now = int(time.time())
        assertion = jwt.encode(dict(sub=who, aud="xin12306-agent", iat=now, exp=now + 45),
                               self.secret, algorithm="HS256")
        response = await self.http.request(method, "/agent-api" + path, headers={
            "X-Agent-Assertion": assertion, "X-Operation-Id": uid()}, json=body)
        check(response.status_code == expected, f"HTTP_{response.status_code}_EXPECTED_{expected}")
        check(response.headers.get("Cache-Control") == "no-store", "CACHE_POLICY")
        return response.json()

    async def reference(self, kind, who="101", *, grant=None, target=None, allow=False, expected=200):
        before = self.report["mcp"]["tool_errors"]
        response = await self.request(who, self.path + "/me/context", {
            "scope_id": self.sid, "kind": kind, "query": QUESTIONS[kind], "target": target or TARGET[kind],
            "credential": self.tokens[grant or who][kind], "allow_model": allow}, expected=expected)
        errors = self.report["mcp"]["tool_errors"] - before
        if expected == 403:
            self.report["mcp"]["expected_denial_errors"] += errors
        else:
            check(errors == 0, "UNEXPECTED_MCP_ERROR")
        return response

    async def setup(self):
        trip = await self.request("101", "/trips", dict(title="临时接驳", alias="甲",
            destination="上海虹桥", date="2032-03-05"))
        self.sid = trip["scope_id"]
        self.path = "/trips/" + trip["trip_id"]
        invite = await self.request("101", self.path + "/invitations", {})
        await self.request("202", "/invitations/" + invite["invitation_id"] + "/accept", {"alias":"乙"})

    async def recommendations(self, kind, source, prior):
        if not self.model:
            return
        # 只有经双方可见性与版本核验的合成内容才可入模。拒绝额外工具、身份或其他来源。
        self.model.allowed[kind] = dict(kind=kind, question=QUESTIONS[kind],
            sources={f"S{i}": item["text"] for i, item in enumerate(source["items"], 1)}, current=prior)
        result = await self.reference(kind, allow=True)
        check(kind in self.report["model_calls"], "MODEL_NOT_CALLED")
        self.report["model_calls"][kind]["result"] = result["model_status"]
        check(result["model_status"] == "MODEL" and result["items"] == source["items"]
              and result["release_id"] == source["release_id"], "MODEL_FALLBACK_OR_STALE_SOURCE")
        suggestions = result["recommendations"]
        check(len(suggestions) == 1 and suggestions[0]["id"] == source["items"][0]["id"], "MODEL_SOURCE")
        pick = suggestions[0]
        if kind == "memory":
            check((pick["field"], pick["value"]) == ("seat_type", "2"), "MODEL_MEMORY")
        else:
            check(pick["field"] == "rule" and "三号门" in pick["value"] and pick["value"].strip() in RULE, "MODEL_RULE")
        self.report["model_calls"][kind]["source_bound"] = True

    async def verify(self, grants, cache, credentials, access, versions, release):
        self.report["stage"] = "private_sources"
        await self.setup()
        before = snapshot(self.store)
        mine = await self.reference("memory")
        other = await self.reference("memory", "202")
        check(mine["items"] == [{"id": "1", "text": MEMORY}] and mine["model_status"] == "OFF"
              and mine["coverage"] == "suggestions" and not mine["recommendations"]
              and [item["id"] for item in other["items"]] == ["2"], "MEMORY_ISOLATION")
        rule = await self.reference("rule")
        other_rule = await self.reference("rule", "202")
        for person, result in (("101", rule), ("202", other_rule)):
            check(result["coverage"] == "unverified" and result["release_id"] == release
                  and result["model_status"] == "OFF" and not result["recommendations"], "RULE_RELEASE")
            check(len(result["items"]) == 1, "RULE_COUNT")
            row = result["items"][0]
            check((row["document_id"], row["version_id"]) == versions[person] and row["id"], "RULE_PROVENANCE")
        # KB 的 Markdown 片段保留标题后的换行；仅在验证正文时去掉外围空白，不篡改原始引文。
        check(rule["items"][0]["text"].strip() == RULE and RULE not in str(other_rule), "RULE_ISOLATION")
        self.report.update(memory_isolated=True, version_bound=True, source_hashes={
            "release": fingerprint(release), "document": fingerprint(versions["101"][0]),
            "version": fingerprint(versions["101"][1]), "evidence": fingerprint(rule["items"][0]["id"])})

        self.report["stage"] = "boundaries"
        for kind in ("memory", "rule"):
            await self.reference(kind, grant="202", expected=403)
        await self.reference("memory", target="another", expected=403)
        await self.reference("rule", target="ungiven", expected=403)
        empty = await self.reference("rule", target="empty", allow=True)
        check(empty["coverage"] == "no_evidence" and empty["model_status"] == "NO_EVIDENCE"
              and not empty["items"] and not empty["recommendations"], "NO_EVIDENCE")
        check(not self.report["model_calls"], "UNAUTHORIZED_MODEL")
        self.report.update(cross_member_denied=2, cross_target_denied=2, no_evidence=True)

        self.report["stage"] = "history"
        await self.recommendations("memory", mine, {})
        check(snapshot(self.store) == before, "CONTEXT_PERSISTED")
        # 本人明确选择一等座，覆盖历史二等座；不能将建议自动视为本次委托。
        await self.request("101", self.path + "/me/mandate", dict(scope_id=self.sid,
            revision=0, start="杭州东", seat_type="1", prefer_late=False, share=False), method="PUT")
        before = snapshot(self.store)
        refreshed = await self.reference("memory")
        check(refreshed == mine, "HISTORY_MUTATED")

        self.report["stage"] = "evidence"
        await self.recommendations("rule", rule, {"seat_type": "1", "prefer_late": False})
        own = await self.request("101", self.path + "/me", method="GET")
        mandate = own["scopes"][0]["mandate"]
        check(mandate["seat_type"] == "1" and mandate["revision"] == 1 and not mandate["share"], "OVERRIDE")
        self.report["explicit_override"] = True
        self.report["stage"] = "revocation"
        cache.revoke(grants["101"]["grantId"])
        kb = credentials["101"]
        access.revoke(access.authenticate(kb["token"]), kb["id"])
        for kind in ("memory", "rule"):
            await self.reference(kind, expected=403)
        check(snapshot(self.store) == before, "CONTEXT_PERSISTED")
        check(len(self.report["model_calls"]) == (2 if self.model else 0), "MODEL_COUNT")
        self.report.update(revoked_denied=2, agent_state_unchanged=True)


async def run(report, codex):
    report["stage"] = "setup"
    sys.path[:0] = [str(AI / "memo"), str(AI / "knowledge-base" / "scripts")]
    with tempfile.TemporaryDirectory(prefix="xin-context-") as tmp, ExitStack() as cleanup:
        root = Path(tmp)
        memo, grants, cache = memo_source(root, cleanup)
        kb, credentials, access, versions, release = kb_source(root / "kb", cleanup)
        store = Store("sqlite:///" + str(root / "travel.db"), clock=lambda: epoch("2032-03-01T12:00:00+08:00"))
        cleanup.callback(store.engine.dispose)
        migrate(store)
        secret = secrets.token_urlsafe(36)
        model = LimitedModel(report["model_calls"]) if codex else None
        counters = report["mcp"]
        async with serve(memo) as memory_url, serve(kb) as rule_url:
            app = create_app(store, None, None, secret, model=model,
                memo=Observed(MemoClient(memory_url, subject_bound=True), counters),
                knowledge=Observed(KnowledgeClient(rule_url), counters))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://agent-test", trust_env=False) as http:
                scenario = Scenario(http, secret, grants, credentials, store, model, report)
                await scenario.verify(grants, cache, credentials, access, versions, release)
        expected = {"memo_memory_search", "kb_identity", "kb_ask"}
        check(counters["schema_rejected"] == 0 and counters["tool_timeouts"] == 0 and
              all(counters[k] > 0 for k in expected) and
              sum(counters[k] for k in expected) == counters["schema_checks"], "MCP_AUDIT")
    report.update(passed=True, stage="complete", cleaned=not root.exists())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true", help="真实 Codex CLI，最多两次，必须指定新结果文件")
    parser.add_argument("--output", type=Path, help="仅新建，不覆盖已有实验")
    args = parser.parse_args()
    if args.codex and not args.output:
        parser.error("--codex 必须指定 --output")
    logging.disable(logging.CRITICAL)
    def interrupt(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupt)
    with ExitStack() as cleanup:
        try:
            out = cleanup.enter_context(args.output.open("x", encoding="utf-8")) if args.output else None
        except OSError:
            raise SystemExit("无法创建结果文件，请指定不存在的文件") from None
        report = dict(passed=False, model=EVAL_MODEL if args.codex else "off",
                      effort=EVAL_EFFORT if args.codex else None, model_calls={}, mcp=Counter())
        try:
            asyncio.run(asyncio.wait_for(run(report, args.codex), 240))
        except (Exception, KeyboardInterrupt) as error:
            report["failure"] = str(error) if isinstance(error, Failure) else type(error).__name__
        data = json.dumps(report, ensure_ascii=False)
        if out:
            out.write(data + "\n")
        print(data)
        if not report["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
