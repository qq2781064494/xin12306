"""完整隔离票务联调的资料夹具：复用两套真实 MCP 和现有私人资料客户端。"""

import asyncio
from collections import Counter
from contextlib import ExitStack
import json
import logging
import os
from pathlib import Path
import signal
import sys


ROOT = Path(__file__).resolve().parents[2]
MEMORY = "席别偏好：我平时坐火车都优先选一等座。"


class ReferenceFailure(RuntimeError):
    """正文仅为脚本内固定标签，不承载资料、凭据和 HTTP 返回。"""


def check(ok, label):
    if not ok:
        raise ReferenceFailure(label)


def fixtures():
    # 仅测试子进程装配来源，不向 Agent 暴露 Memo 数据库或 KB 目录。
    sys.path[:0] = [str(ROOT / "ai/agents/tests"), str(ROOT / "ai/memo"),
                    str(ROOT / "ai/knowledge-base/scripts")]
    import integration_references
    return integration_references


def write_private(path, data, *, replace=False):
    target = path.with_name(path.name + ".tmp") if replace else path
    with target.open("w" if replace else "x", encoding="utf-8") as stream:
        os.chmod(target, 0o600)
        json.dump(data, stream, ensure_ascii=False)
    if replace:
        target.replace(path)


def source_child(cfg):
    fixture = fixtures()
    logging.disable(logging.CRITICAL)
    root, members = Path.cwd(), cfg["members"]

    async def serve():
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        with ExitStack() as cleanup:
            memo, grants, memory_access = fixture.memo_source(root, cleanup, members, MEMORY)
            kb, credentials, knowledge_access, versions, release = fixture.kb_source(root / "kb", cleanup, members)
            async with fixture.serve(memo, cfg["memo_port"]), fixture.serve(kb, cfg["knowledge_port"]):
                write_private(root / "credentials.json", dict(memory=grants, rule=credentials,
                    versions=versions, release=release))
                revoked = False
                while True:
                    if not revoked and (root / "revoke-A").exists():
                        # 运维撤权仅通过本次私有目录的测试控制信号，不注册额外 HTTP/MCP 写工具。
                        memory_access.revoke(grants[members[0]]["grantId"])
                        token = credentials[members[0]]
                        knowledge_access.revoke(knowledge_access.authenticate(token["token"]), token["id"])
                        write_private(root / "revoked-A.json", {"memory": True, "rule": True})
                        revoked = True
                    await asyncio.sleep(.05)

    try:
        asyncio.run(serve())
    except asyncio.CancelledError:
        pass


def observed(client, path, counters):
    fixture = fixtures()

    class Recorded(fixture.Observed):
        async def record(self, call):
            try:
                return await super().record(call)
            finally:
                # 同一事件循环在无 await 的更新段写出快照，只保存计数，不保存参数或内容。
                write_private(path, dict(self.counters), replace=True)

    return Recorded(client, counters)


class ReferenceChecks:
    def __init__(self, services, users, *, codex):
        self.services, self.users, self.codex = services, users, codex
        self.fixture = fixtures()
        self.credentials = json.loads((services.root / "references/credentials.json").read_text())
        self.report = dict(cross_member_denied=0, cross_target_denied=0, revoked_denied=0,
                           expected_denial_tool_errors=0)

    def metrics(self):
        path = self.services.root / "agent/reference-metrics.json"
        return Counter(json.loads(path.read_text())) if path.exists() else Counter()

    def lookup(self, kind, who=None, *, grant_owner=None, target=None, model=False, expected=200):
        who = who or self.users[0]
        subject = (grant_owner or who).subject
        grant = self.credentials[kind][subject]
        token = grant["accessToken"] if kind == "memory" else grant["token"]
        before = self.metrics()["tool_errors"]
        result = who.call("POST", self.resource + "/me/context", dict(scope_id=self.sid, kind=kind,
            target=target or self.fixture.TARGET[kind], query=self.fixture.QUESTIONS[kind],
            credential=token, allow_model=model), status=expected)
        errors = self.metrics()["tool_errors"] - before
        if expected == 403:
            self.report["expected_denial_tool_errors"] += errors
        else:
            check(errors == 0, "REFERENCE_UNEXPECTED_TOOL_ERROR")
        return result

    def recommend(self, kind, source, current):
        if not self.codex:
            check(source["model_status"] == "OFF" and not source["recommendations"], "MODEL_DISABLED")
            return
        packet = dict(kind=kind, question=self.fixture.QUESTIONS[kind],
            sources={f"S{i}": item["text"] for i, item in enumerate(source["items"], 1)}, current=current)
        # 只准许本次已经验证的合成引文。模型仍不接收凭据、会员号、文档 ID 或票务状态。
        self.services.private_file("agent/reference-allow-" + kind + ".json", json.dumps(packet, ensure_ascii=False))
        result = self.lookup(kind, model=True)
        check(result["model_status"] == "MODEL" and result["items"] == source["items"]
              and result["release_id"] == source["release_id"], "REFERENCE_MODEL_OR_SOURCE")
        rows = result["recommendations"]
        check(len(rows) == 1 and rows[0]["id"] == source["items"][0]["id"], "REFERENCE_MODEL_BINDING")
        if kind == "memory":
            check((rows[0]["field"], rows[0]["value"]) == ("seat_type", "1"), "HISTORICAL_PREFERENCE")
        else:
            check(rows[0]["field"] == "rule" and "三号门" in rows[0]["value"]
                  and rows[0]["value"] in source["items"][0]["text"], "RULE_QUOTE")
        self.report[kind + "_model_bound"] = True

    def before_mandates(self, resource, sid):
        self.resource, self.sid = resource, sid
        a, b = self.users
        self.receipts = self.services.sql("SELECT COUNT(*) FROM train12306_agent.agent_receipt;")
        memory, other = self.lookup("memory"), self.lookup("memory", b)
        check(memory["items"] == [{"id": "1", "text": MEMORY}]
              and [r["id"] for r in other["items"]] == ["2"], "PRIVATE_MEMORIES")
        rule, other_rule = self.lookup("rule"), self.lookup("rule", b)
        for user, result in ((a, rule), (b, other_rule)):
            doc, version = self.credentials["versions"][user.subject]
            check(result["release_id"] == self.credentials["release"] and result["coverage"] == "unverified"
                  and len(result["items"]) == 1 and result["items"][0]["document_id"] == doc
                  and result["items"][0]["version_id"] == version, "RULE_PROVENANCE")
        check(rule["items"][0]["text"].strip() == self.fixture.RULE
              and self.fixture.RULE not in str(other_rule), "PRIVATE_RULES")
        for kind in ("memory", "rule"):
            self.lookup(kind, grant_owner=b, expected=403)
            self.report["cross_member_denied"] += 1
        for kind, target in (("memory", "another"), ("rule", "ungiven")):
            self.lookup(kind, target=target, expected=403)
            self.report["cross_target_denied"] += 1
        empty = self.lookup("rule", target="empty", model=True)
        check(empty["coverage"] == "no_evidence" and empty["model_status"] == "NO_EVIDENCE"
              and not empty["items"] and not empty["recommendations"], "EMPTY_EVIDENCE")
        self.recommend("memory", memory, {})
        check(self.services.sql("SELECT COUNT(*) FROM train12306_agent.agent_receipt;") == self.receipts,
              "CONTEXT_CREATED_RECEIPTS")
        self.report.update(private_memory=True, versioned_evidence=True, no_evidence_no_model=True)

    def after_mandates(self):
        own = self.users[0].call("GET", self.resource + "/me")["scopes"][0]["mandate"]
        check(own["seat_type"] == "2" and own["revision"] == 1, "EXPLICIT_SEAT_OVERRIDE")
        self.recommend("rule", self.lookup("rule"), {k: own[k] for k in ("seat_type", "prefer_late")})
        self.report["explicit_override"] = True

    def after_agreement(self):
        a, b = self.users
        own = a.call("GET", self.resource + "/me")["scopes"][0]["mandate"]
        check(own["seat_type"] == "2" and self.lookup("memory")["items"][0]["text"] == MEMORY,
              "HISTORY_OR_CURRENT_CHANGED")
        receipts = self.services.sql("SELECT COUNT(*) FROM train12306_agent.agent_receipt;")
        self.services.private_file("references/revoke-A", "")
        import time
        deadline = time.monotonic() + 5
        acknowledged = self.services.root / "references/revoked-A.json"
        while not acknowledged.exists() and time.monotonic() < deadline:
            time.sleep(.03)
        check(acknowledged.exists(), "REVOKE_ACK")
        for kind in ("memory", "rule"):
            self.lookup(kind, expected=403)
            self.report["revoked_denied"] += 1
            check(self.lookup(kind, b)["items"], "OTHER_MEMBER_REVOKED")
        check(self.services.sql("SELECT COUNT(*) FROM train12306_agent.agent_receipt;") == receipts,
              "CONTEXT_CREATED_RECEIPTS")
        shared = a.call("GET", self.resource)
        check(MEMORY not in str(shared) and self.fixture.RULE not in str(shared), "PUBLIC_REFERENCE_LEAK")
        counters = self.metrics()
        tools = ("memo_memory_search", "kb_identity", "kb_ask")
        check(all(counters[k] > 0 for k in tools) and counters["schema_rejected"] == 0
              and counters["tool_timeouts"] == 0 and sum(counters[k] for k in tools) == counters["schema_checks"]
              and counters["tool_errors"] == self.report["expected_denial_tool_errors"], "REFERENCE_METRICS")
        self.report.update(mcp=dict(counters), no_public_leak=True, no_task_receipt=True)
        return self.report
