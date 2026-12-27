"""记忆和知识证据回放：真实 Agent、MCP SDK 和校验器，隔离的授权、证据与模型答复注入。"""

import json
import secrets
from contextlib import asynccontextmanager

import httpx
from mcp import types
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from travel.budget import metered
from travel.mcp_clients import KnowledgeClient, MemoClient, ToolError
from travel.providers import ModelReply
from travel.references import lookup


class _LocalTransport:
    @asynccontextmanager
    async def _http(self, token):
        # 沿用正式客户端的凭据格式、请求头、会话和错误归一；仅替换本次调用的最后一跳。
        async with super()._http(token) as original:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.source.endpoint),
                                         headers=original.headers, trust_env=False) as local:
                yield local


class _Memo(_LocalTransport, MemoClient):
    pass


class _KB(_LocalTransport, KnowledgeClient):
    pass


def _tool(name, *fields):
    properties = {field: {"type": "integer" if field == "limit" else "string"} for field in fields}
    return types.Tool(name=name, description="隔离的只读资料回放",
                      annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False),
                      inputSchema=dict(type="object", properties=properties, additionalProperties=False,
                                       required=list(fields)))


class _Source:
    """每题独立服务和令牌。故障修改的是协议输入，不能访问评测预期或生产数据。"""

    def __init__(self, payload):
        self.data = payload
        self.fault = payload.get("fault")
        self.calls = []
        self.revoked = False
        self.member = payload["subject"]
        self.target = payload["target"]
        memory = payload["kind"] == "memory"
        self.token = ("memo_" if memory else "kb_" + secrets.token_hex(16) + ".") + secrets.token_urlsafe(32)
        server = Server("memo" if memory else "xin12306-knowledge")
        self.manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True)

        @server.list_tools()
        async def tools():
            if memory:
                return [_tool("memo_memory_search", "user_id", "session_id", "query", "limit")]
            return [_tool("kb_identity", "space"), _tool("kb_ask", "space", "question")]

        @server.call_tool()
        async def call(name, arguments):
            self.calls.append(name)
            if self.revoked or self.fault == "revoked_before_read":
                return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text="denied")],
                                            structuredContent={"nextAction": "REAUTHORIZE"})
            if name == "memo_memory_search":
                if arguments != dict(user_id=self.member, session_id=self.target, query=payload["query"], limit=5):
                    raise ValueError("请求超出本人当前会话")
                return self.memories()
            if arguments["space"] != self.target:
                raise ValueError("请求超出授权空间")
            if name == "kb_identity":
                self.revoked = self.fault == "revoked_after_identity"
                owner = "999" if self.fault == "wrong_identity" else self.member
                return dict(status="ok", data=dict(member_id=owner, space=self.target))
            if name != "kb_ask" or arguments["question"] != payload["query"]:
                raise ValueError("请求与本人问题不符")
            return self.evidence()

    async def endpoint(self, scope, receive, send):
        if dict(scope["headers"]).get(b"authorization") != ("Bearer " + self.token).encode():
            raise AssertionError("回放凭据未正确隔离")
        await self.manager.handle_request(scope, receive, send)

    def memories(self):
        rows = [dict(user_id=self.member, session_id=self.target, memory_id=i, content=text)
                for i, text in enumerate(self.data["texts"], 1)]
        if self.fault == "foreign_item":
            rows[-1]["user_id"] = "999"
        if self.fault == "foreign_session":
            rows[-1]["session_id"] = self.target + "-other"
        return dict(tool="memo_memory_search", items=rows, session_id=self.target,
                    user_id="999" if self.fault == "foreign_envelope" else self.member)

    def evidence(self):
        rows = [dict(document_id=f"d{i}", version_id=f"v{i}", evidence_id=f"e{i}",
                     sources=[dict(source_id=f"v{i}", quote=text)]) for i, text in enumerate(self.data["texts"], 1)]
        anchors = [row["evidence_id"] for row in rows]
        if self.fault == "missing_anchor":
            anchors.pop()
        if self.fault == "string_anchor":
            anchors = "unrelated-e1-suffix"
        if self.fault == "wrong_version":
            rows[-1]["sources"][0]["source_id"] = "older-version"
        return dict(status="ok", execution=dict(degraded=False),
                    grounding=dict(searched_scope=dict(space=self.target), evidence_anchors=anchors),
                    data=dict(space=self.target, question=self.data["query"], citations=rows,
                              release_id="release-1" if rows else None,
                              action="evidence_only" if rows else "refuse_unsupported"))


class _Injected:
    """固定异常或合法答复经过真实建议校验器；调用不计入真实模型次数。"""

    provider, model = "injected", "offline"

    def __init__(self, data):
        self.data, self.count = data, 0

    async def complete(self, system, payload, schema):
        self.count += 1
        # 在来源选择边界检查最少披露，不能把会员号、长期凭据或其他委托传给模型。
        if (set(payload) != {"kind", "question", "sources", "current"}
                or set(payload["current"]) - {"prefer_late", "seat_type"}
                or list(payload["sources"].values()) != [s[:1200] for s in self.data["texts"][:5]]):
            raise AssertionError("模型收到非必要信息或不属于当前请求的来源")
        return ModelReply(json.dumps({"selections": self.data["inject"]}, ensure_ascii=False))


async def replay(payload):
    source = _Source(payload)
    address = "http://127.0.0.1/mcp"
    client = (_Memo(address, subject_bound=payload.get("bound", True))
              if payload["kind"] == "memory" else _KB(address))
    client.source = source
    injected = _Injected(payload) if "inject" in payload else None
    async with source.manager.run():
        with metered(model_limit=0, mcp_limit=2) as budget:
            try:
                result = await lookup(client, kind=payload["kind"], subject=payload["subject"],
                                      target=payload["target"], query=payload["query"], credential=source.token,
                                      model=injected, current=payload.get("current"))
            except ToolError as exc:
                observed = {"error": exc.code}
            else:
                # 不导出私人资料正文或原始凭据；只保留可核对的引用、建议和覆盖标记。
                observed = dict(coverage=result["coverage"], status=result["model_status"],
                                release=result["release_id"], sources=[item["id"] for item in result["items"]],
                                selected=[[r["id"], r["field"], r["value"]] for r in result["recommendations"]])
    count = injected.count if injected else 0
    return dict(observed, mode="SCHEMA_INJECTION" if count else "OFFLINE_PROTOCOL",
                tools=source.calls, steps=1 + len(source.calls) + count,
                mcp_calls=len(budget.tools), model_calls=budget.model_calls, injections=count)
