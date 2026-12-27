"""同行私人决策的统一模型契约；当前使用独立的 Codex CLI 短会话。"""

import asyncio
import json
import os
import re
import signal
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .budget import current_budget


class ModelError(Exception):
    """仅向任务层提供稳定错误码，不携带提示词、CLI 日志或服务端错误正文。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ModelReply:
    text: str = field(repr=False)
    input_tokens: int | None = None
    output_tokens: int | None = None
    # 缓存命中已包含在 CLI 的输入统计中，不能再次累加。
    cached_input_tokens: int | None = None


class ModelProvider(Protocol):
    """工作流只依赖本轮输入、目标结构和最终答复，不接收终端、工具或会话句柄。"""

    provider: str
    model: str

    async def complete(self, system: str, payload: dict, schema: dict) -> ModelReply: ...


_MAX_BYTES = 1024 * 1024
# 所有付费评测入口统一使用显式档位，CLI 默认模型变化不应意外改变成本。
EVAL_MODEL = "gpt-6-luna"
EVAL_EFFORT = "medium"


def _failure(event):
    # CLI 的 turn.failed 使用嵌套 error；部分连接错误直接给出顶层 message。
    error = event.get("error") or event
    message = (str(error.get("message", "")) if isinstance(error, dict) else str(error)).lower()
    if re.search(r"\b(401|403|unauthorized|forbidden)\b|not logged in|codex login|authentication failed", message):
        return "AUTH"
    if re.search(r"\b429\b|rate limit|usage limit|quota exceeded", message):
        return "RATE_LIMIT"
    if re.search(r"\b400\b|invalid schema|unsupported model|model .*not supported", message):
        return "BAD_REQUEST"
    if "timed out" in message or "timeout" in message:
        return "TIMEOUT"
    return "UNAVAILABLE"


async def _response(process):
    text, usage, failure, done = None, None, None, False
    size = 0
    # 逐行消费事件，遇到工具立即停止整个进程组；绝不把推理条目或过程消息传回界面。
    async for line in process.stdout:
        size += len(line)
        if size > _MAX_BYTES or done:
            raise ModelError("INVALID_RESPONSE")
        event = json.loads(line)
        kind = event["type"]
        if kind in ("item.started", "item.updated", "item.completed"):
            item = event["item"]
            if item["type"] not in ("agent_message", "reasoning"):
                raise ModelError("TOOL_CALL")
            if item["type"] == "agent_message" and kind == "item.completed":
                text = item["text"]
        elif kind == "error":
            # CLI 可能在重连后完成同一轮，只有最终失败时才对外报告错误。
            failure = _failure(event)
        elif kind == "turn.failed":
            code = _failure(event)
            raise ModelError(failure if failure and code == "UNAVAILABLE" else code)
        elif kind == "turn.completed":
            usage, done = event.get("usage"), True
    if await process.wait() or (failure and not done):
        raise ModelError(failure or "UNAVAILABLE")
    if not done or not isinstance(text, str) or not text.strip() or re.search(r"</?(think|reasoning)>", text, re.I):
        raise ModelError("INVALID_RESPONSE")

    def count(key):
        value = usage.get(key) if isinstance(usage, dict) else None
        return value if type(value) is int and value >= 0 else None

    return ModelReply(text.strip(), count("input_tokens"), count("output_tokens"), count("cached_input_tokens"))


class ModelClient:
    def __init__(self, provider: str = "codex", model: str = "", *, timeout: int = 60, codex_bin: str = "codex",
                 reasoning_effort: str | None = None):
        if (provider != "codex" or type(timeout) is not int or not 1 <= timeout <= 600
                or not codex_bin or not isinstance(model, str) or model.startswith("-") or re.search(r"\s|\x00", model)):
            raise ModelError("CONFIG")
        if reasoning_effort not in (None, "low", "medium", "high"):
            raise ModelError("CONFIG")
        self.provider, self.model, self.reasoning_effort = provider, model, reasoning_effort
        self.timeout, self.codex_bin = timeout, codex_bin

    async def complete(self, system: str, payload: dict, schema: dict) -> ModelReply:
        try:
            # 整轮共用总时限；提示仅从 stdin 传入，不出现在进程列表。
            user = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            prompt = f"仅处理下列数据，不调用工具，不访问任何文件。\n{system}\n输入 JSON：\n{user}"
            encoded = prompt.encode()
            budget = current_budget()
            if budget and not budget.reserve_model(len(encoded) + len(json.dumps(schema).encode())):
                raise ModelError("BUDGET")
            reply = None
            try:
                async with asyncio.timeout(min(self.timeout, budget.remaining()) if budget else self.timeout):
                    reply = await self._codex(encoded, schema)
                    return reply
            finally:
                if budget:
                    budget.finish_model(reply)
        except TimeoutError:
            raise ModelError("TIMEOUT") from None
        except (FileNotFoundError, PermissionError):
            raise ModelError("CONFIG") from None
        except OSError:
            raise ModelError("UNAVAILABLE") from None
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise ModelError("INVALID_RESPONSE") from None

    async def _codex(self, prompt, schema):
        # 只保留 CLI 所需的环境及其自身登录态，不传递项目的数据库、模型或 MCP 凭据。
        environment = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR", "CODEX_HOME") if k in os.environ}
        with tempfile.TemporaryDirectory(prefix="trip-decision-") as directory:
            path = Path(directory) / "output.json"
            path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            args = [self.codex_bin, "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                    "--sandbox", "read-only", "--json", "--output-schema", str(path),
                    "-c", 'approval_policy="never"', "-c", 'web_search="disabled"', "-c", "analytics.enabled=false",
                    "-c", "project_doc_max_bytes=0", "-c", "mcp_servers={}"]
            for name in ("apps", "plugins", "hooks", "shell_tool", "multi_agent", "browser_use",
                         "computer_use", "image_generation", "view_image", "memories"):
                args += ["--disable", name]
            if self.model:
                args.extend(["--model", self.model])
            if self.reasoning_effort:
                args.extend(["-c", f'model_reasoning_effort="{self.reasoning_effort}"'])
            process = await asyncio.create_subprocess_exec(
                *args, "-", cwd=directory, env=environment, stdin=asyncio.subprocess.PIPE, limit=_MAX_BYTES,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
            try:
                process.stdin.write(prompt)
                await process.stdin.drain()
                process.stdin.close()
                return await _response(process)
            finally:
                # 超时、工具调用或任务被撤销时同时终止 CLI 包装器和其派生进程。
                if process.returncode is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    # 子进程被终止时若 stdout 缓冲已满，先排空管道，避免 wait 永久阻塞。
                    while await process.stdout.read(65536):
                        pass
                    await process.wait()


def evaluation_client(model="", timeout=90):
    """显式绑定评测请求；空名称也不允许退回 CLI 默认值。"""
    return ModelClient(model=model or EVAL_MODEL, timeout=timeout, reasoning_effort=EVAL_EFFORT)
