"""本轮私有回环代理：在真实票务工具处理后丢一次回包，不修改业务状态或响应内容。"""

from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import signal
import socket
import threading
import time
from urllib.parse import urlsplit

import httpx
from httpx_sse import EventSource
from jsonschema import Draft202012Validator, SchemaError


def rpc_reply(response):
    """交给 SSE/JSON 解析器读取协议，业务终态仍由真实 MCP 和 Agent 核对。"""
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        for event in EventSource(response).iter_sse():
            if event.data:
                value = json.loads(event.data)
                if isinstance(value, dict) and "result" in value:
                    return value
        return {}
    return response.json()


class FaultState:
    def __init__(self, path, hold=False, *, drop_submit=True, fail_prepare_at=None):
        self.path, self.lock = Path(path), threading.Lock()
        self.calls, self.submitted, self.checked = Counter(), set(), set()
        self.dropped = 0
        self.hold = hold
        self.drop_submit, self.fail_prepare_at = drop_submit, fail_prepare_at
        self.prepare_failures, self.failed_prepares = 0, set()
        self.schemas = {}
        self.schema_checks = self.schema_rejected = self.schema_unavailable = 0
        self.unknown_tool_calls = 0

    def snapshot(self):
        return dict(calls=dict(self.calls), dropped_submit_replies=self.dropped,
                    held_submit_replies=self.dropped if self.hold else 0,
                    submitted_operations=len(self.submitted),
                    checked_original=bool(self.submitted) and self.submitted <= self.checked,
                    injected_prepare_failures=self.prepare_failures,
                    checked_failed_prepare=bool(self.failed_prepares) and self.failed_prepares <= self.checked,
                    schema_checks=self.schema_checks, schema_rejected=self.schema_rejected,
                    schema_unavailable=self.schema_unavailable, unknown_tool_calls=self.unknown_tool_calls)

    def catalog(self, response):
        from travel.booking_client import BookingClient
        # 沿用真实服务刚返回的目录，不硬编码参数或另发请求；不将目录和请求正文写入结果。
        if not 200 <= response.status_code < 300:
            return
        try:
            tools = rpc_reply(response).get("result", {}).get("tools", [])
        except (ValueError, TypeError, AttributeError):
            return
        if not isinstance(tools, list):
            return
        with self.lock:
            for tool in tools:
                if not isinstance(tool, dict) or tool.get("name") not in BookingClient.allowed:
                    continue
                spec = tool.get("inputSchema")
                try:
                    Draft202012Validator.check_schema(spec)
                except (SchemaError, TypeError):
                    continue
                self.schemas[tool["name"]] = Draft202012Validator(spec)

    def save(self):
        # 只写工具名、计数和关联布尔值，不写请求、令牌、操作号或响应正文。
        path = self.path.with_suffix(".tmp")
        path.write_text(json.dumps(self.snapshot()), encoding="utf-8")
        path.chmod(0o600)
        path.replace(self.path)

    def received(self, tool, arguments):
        from travel.booking_client import BookingClient
        with self.lock:
            if isinstance(tool, str) and tool in BookingClient.allowed:
                self.calls[tool] += 1
                schema = self.schemas.get(tool)
                if schema is None:
                    self.schema_unavailable += 1
                else:
                    try:
                        valid = schema.is_valid(arguments)
                    except Exception:
                        # 观察器故障不能把业务响应替换为502；完整审计会因 unavailable 非零而失败。
                        self.schema_unavailable += 1
                    else:
                        self.schema_checks += 1
                        self.schema_rejected += int(not valid)
                operation = arguments.get("operationId") if isinstance(arguments, dict) else None
                if isinstance(operation, str):
                    key = hashlib.sha256(operation.encode()).hexdigest()
                    if tool == "submit_booking":
                        self.submitted.add(key)
                    elif tool == "get_booking_status":
                        self.checked.add(key)
                    if tool == "prepare_booking" and self.calls[tool] == self.fail_prepare_at and not self.prepare_failures:
                        # 第一个人已经出票，第二个人的准备尚未送到业务端；同号核查后才可重试。
                        self.prepare_failures = 1
                        self.failed_prepares.add(key)
                        self.save()
                        return True
                self.save()
            else:
                self.unknown_tool_calls += 1
                self.save()
        return False

    def drop(self, tool, response):
        if not self.drop_submit or tool != "submit_booking" or not 200 <= response.status_code < 300:
            return False
        try:
            result = rpc_reply(response).get("result")
            successful = isinstance(result, dict) and result.get("isError") is not True
        except (ValueError, TypeError, RuntimeError):
            successful = False
        with self.lock:
            if successful and not self.dropped:
                self.dropped = 1
                self.save()
                return True
        return False


def serve(cfg):
    target = httpx.URL(cfg["target"])
    if target.scheme != "http" or target.host != "127.0.0.1" or target.userinfo or target.query or target.fragment:
        raise ValueError("proxy requires an owned loopback target")
    state = FaultState(Path.cwd() / "metrics.json", cfg.get("hold", False),
                       drop_submit=cfg.get("drop_submit", True), fail_prepare_at=cfg.get("fail_prepare_at"))
    hops = {"host", "connection", "content-length", "transfer-encoding", "content-encoding", "keep-alive"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def forward(self):
            incoming = urlsplit(self.path)
            if incoming.path not in ("/mcp", "/mcp/", "/auth/delegations/current"):
                self.send_error(404)
                return
            length = int(self.headers.get("content-length", 0))
            if not 0 <= length <= 1024 * 1024:
                self.send_error(413)
                return
            body = self.rfile.read(length)
            tool = None
            try:
                packet = json.loads(body) if body else {}
                if isinstance(packet, dict) and packet.get("method") == "tools/call":
                    params = packet.get("params", {})
                    tool = params.get("name")
                    if state.received(tool, params.get("arguments", {})):
                        self.send_error(503, "temporary preparation failure")
                        return
                headers = {k: v for k, v in self.headers.items() if k.lower() not in hops}
                uri = target.copy_with(path=incoming.path, query=incoming.query.encode())
                with httpx.Client(timeout=20, trust_env=False, follow_redirects=False) as http:
                    response = http.request(self.command, uri, headers=headers, content=body)
                if isinstance(packet, dict) and packet.get("method") == "tools/list":
                    state.catalog(response)
                if state.drop(tool, response):
                    if state.hold:
                        # 由父进程在 API 崩溃后释放；等待期间不持有计数锁，核单请求可继续经过代理。
                        deadline = time.monotonic() + 20
                        while not (Path.cwd() / "release").exists() and time.monotonic() < deadline:
                            time.sleep(.01)
                    # 真实上游已完成工具调用才断开本次连接；后续核单与重复请求恢复正常转发。
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    return
                self.send_response(response.status_code)
                for key, value in response.headers.items():
                    if key.lower() not in hops:
                        self.send_header(key, value)
                self.send_header("content-length", str(len(response.content)))
                self.end_headers()
                self.wfile.write(response.content)
            except Exception:
                # 上游不可用只返回固定错误，原请求和内部服务地址不进入日志或响应。
                self.close_connection = True
                try:
                    self.send_error(502, "temporary upstream failure")
                except OSError:
                    pass

        do_GET = forward
        do_POST = forward
        do_DELETE = forward

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, *_):
            pass

    def interrupt(*_):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, interrupt)
    with Server(("127.0.0.1", cfg["port"]), Handler) as server:
        try:
            server.serve_forever(poll_interval=.1)
        except KeyboardInterrupt:
            pass
