"""同行 Agent 的独立只读 MCP。签发和撤销只在 Memo 运维进程内执行。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Annotated

from mcp import types
from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
import uvicorn

from app.integrations.redis import get_redis_connection
from app.ops.service import MemoOpsService


_KEY = "memo:member-mcp:read:"
_TOKEN = re.compile(r"Bearer (memo_[A-Za-z0-9_-]{43})")


@dataclass(frozen=True)
class Grant:
    user_id: str
    session_id: str
    expires_at: int


class MemberGrants:
    """复用 Memo 自有 Redis。单一用途的随机凭据不能作为会员登录或其他 MCP 的令牌。"""

    def __init__(self, redis, clock=time.time):
        self.redis, self.clock = redis, clock

    def issue(self, user_id: str, session_id: str, ttl_seconds: int = 600) -> dict:
        # 运维方须先核实同号会员与私人会话归属；不能从 HTTP 请求中自行申请委托。
        if not re.fullmatch(r"[1-9][0-9]{0,18}", user_id):
            raise ValueError("Invalid member ID")
        if not (1 <= len(session_id) <= 100 and session_id == session_id.strip() and session_id.isprintable()):
            raise ValueError("Invalid session")
        if not 1 <= ttl_seconds <= 3600:
            raise ValueError("Invalid grant lifetime")
        token = "memo_" + secrets.token_urlsafe(32)
        grant_id = hashlib.sha256(token.encode()).hexdigest()
        grant = Grant(user_id, session_id, int(self.clock()) + ttl_seconds)
        if not self.redis.set(_KEY + grant_id, json.dumps(asdict(grant)), ex=ttl_seconds, nx=True):
            raise RuntimeError("Grant not issued")
        return {"grantId": grant_id, "accessToken": token, "expiresAt": grant.expires_at}

    def revoke(self, grant_id: str):
        if not re.fullmatch("[a-f0-9]{64}", grant_id):
            raise ValueError("Invalid grant ID")
        self.redis.delete(_KEY + grant_id)

    async def resolve(self, grant_id: str) -> Grant | None:
        # 原有 redis 连接是同步的，不能阻塞 HTTP 事件循环；不做进程内缓存。
        raw = await asyncio.to_thread(self.redis.get, _KEY + grant_id)
        if raw is None:
            return None
        grant = Grant(**json.loads(raw))
        return grant if grant.expires_at > self.clock() else None


class _Authorize:
    def __init__(self, app, grants):
        self.app, self.grants = app, grants

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        headers = Headers(scope=scope).getlist("authorization")
        bearer = _TOKEN.fullmatch(headers[0]) if len(headers) == 1 else None
        grant_id = hashlib.sha256(bearer[1].encode()).hexdigest() if bearer else None
        try:
            grant = await self.grants.resolve(grant_id) if grant_id else None
        except Exception:
            return await Response(status_code=503)(scope, receive, private)
        if not grant:
            return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, private)

        # 每个 HTTP 请求重新鉴权。工具从服务端请求上下文获取绑定，而非信任 MCP 会话号或模型参数。
        scope.setdefault("state", {})["memo_access"] = (grant_id, grant)
        return await self.app(scope, receive, private)


def _reply(body: dict, *, error=False) -> types.CallToolResult:
    return types.CallToolResult(isError=error, structuredContent=body,
        content=[types.TextContent(type="text", text=json.dumps(body, ensure_ascii=False))])


def create_member_app(grants: MemberGrants, ops_service: MemoOpsService | None = None):
    """单独注册查询工具，不导入旧入口的写工具、历史会话或调试工具。"""
    service = ops_service or MemoOpsService()
    server = FastMCP("memo", stateless_http=True, json_response=True, log_level="WARNING",
                     host="127.0.0.1", streamable_http_path="/mcp")

    @server.tool(name="memo_memory_search", annotations=types.ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def search(ctx: Context, user_id: str, session_id: str,
                     query: Annotated[str, Field(min_length=1, max_length=1000)],
                     limit: Annotated[int, Field(ge=1, le=5)] = 5) -> types.CallToolResult:
        """只搜索获准的本人私人会话内仍然生效的 L1 记忆。"""
        denied = _reply({"nextAction": "REAUTHORIZE"}, error=True)
        grant_id, grant = ctx.request_context.request.state.memo_access
        if (user_id, session_id) != (grant.user_id, grant.session_id):
            return denied
        if not query.strip():
            return _reply({"code": "INVALID_QUERY"}, error=True)
        try:
            result = await service.memory_search(user_id=grant.user_id, session_id=grant.session_id,
                                                 query=query, limit=limit, private_session=True)
            # 查库期间也可能撤权；按原始主体和会话核对每一行后只交付最小字段。
            if await grants.resolve(grant_id) != grant:
                return denied
            if (result["user_id"], result["session_id"]) != (user_id, session_id):
                return denied
            items = []
            for item in result["items"][:limit]:
                if (item["user_id"], item["session_id"]) != (user_id, session_id):
                    return denied
                if not item["content"].strip() or len(item["content"]) > 4000:
                    # Agent 不接受空值或超长文本；截断可能反转带有例外条件的偏好。
                    continue
                items.append({k: item[k] for k in ("memory_id", "user_id", "session_id", "content")})
            return _reply(dict(tool="memo_memory_search", user_id=user_id, session_id=session_id, items=items))
        except Exception:
            # SQL 异常可能含查询参数和用户私有文本，不回传给调用方。
            return _reply({"code": "MEMORY_UNAVAILABLE"}, error=True)

    app = server.streamable_http_app()
    app.add_middleware(_Authorize, grants=grants)
    return app


def main():
    parser = argparse.ArgumentParser(description="Memo 会员私有会话只读入口")
    modes = parser.add_subparsers(dest="mode", required=True)
    serve = modes.add_parser("serve")
    serve.add_argument("--port", type=int, default=8014)
    issue = modes.add_parser("issue", help="仅限已核实会员和会话归属的受信维护者")
    issue.add_argument("--user-id", required=True)
    issue.add_argument("--session-id", required=True)
    issue.add_argument("--ttl-seconds", type=int, default=600)
    issue.add_argument("--output", type=Path, required=True)
    revoke = modes.add_parser("revoke")
    revoke.add_argument("--grant-id", required=True)
    args = parser.parse_args()
    with get_redis_connection() as redis:
        grants = MemberGrants(redis)
        if args.mode == "serve":
            uvicorn.run(create_member_app(grants), host="127.0.0.1", port=args.port, access_log=False)
        elif args.mode == "issue":
            # 明文令牌只交给新建的受限文件，不进入进程命令行、标准输出或日志。
            fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            issued = None
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    issued = grants.issue(args.user_id, args.session_id, args.ttl_seconds)
                    json.dump(issued, out)
            except Exception:
                # 保留已存在的文件；签发后交付失败则仅撤销刚创建的委托。
                args.output.unlink(missing_ok=True)
                if issued:
                    grants.revoke(issued["grantId"])
                raise
            print("grantId:", issued["grantId"])
        else:
            grants.revoke(args.grant_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Memo 会员入口操作失败：{type(exc).__name__}") from None
