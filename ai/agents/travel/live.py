"""正式私人委托的可选本机绑定；只消费受控提示与内置金额动作，不运行外部补丁。"""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .advisor import InvalidSuggestion, checked
from .budget_evidence import budget_evidence
from .feedback import FeedbackConfig, private_token, sender
from .interpret import QUESTIONS, SCHEMA, declared_mandate, interpret, slot_parts, validate_mandate
from .prompt_runtime import BASE_HASH, PromptChoice, combine_prompt
from .providers import EVAL_EFFORT, EVAL_MODEL, evaluation_client


# 固定从项目私有配置读取。不能让用户请求、前端字段或其他服务继承的环境选择凭据路径。
CONFIG = Path(__file__).resolve().parents[3] / "config/local/gprsi-live.json"
SOURCE_HASH = sha256(Path(__file__).with_name("interpret.py").read_bytes()).hexdigest()
_UNITS = {"none": (), "explicit_fen": ("fen",), "explicit_yuan": ("yuan",),
          "explicit_money": ("fen", "yuan")}


def validate_with_rule(text, result, rule="none"):
    """线上与独立评测共享此校验器；先由 guard 校验 SCHEMA，再核验所有逐字引文。"""
    if rule not in _UNITS:
        raise InvalidSuggestion("未授权金额规则")
    if rule == "none" or "slots" not in result:
        return validate_mandate(text, result)
    parts = slot_parts(result, text)
    evidence = budget_evidence(text)
    slot = result["slots"]["budget"]
    recovered = None
    if evidence and evidence["unit"] in _UNITS[rule]:
        # 只补本人明确的单票硬上限，绝不覆盖已有澄清、他人或群体槽位。
        if slot["state"] == "ABSENT":
            recovered = evidence["cents"]
        elif slot["state"] == "VALUE" and Decimal(slot["value"]) * 100 != evidence["cents"]:
            # 金额与原文冲突时仅挂起这一项，保留其余已验证字段。
            parts["items"] = [item for item in parts["items"] if item["field"] != "budget"]
            parts["unclear"].append("budget")
    final = validate_mandate(text, parts)
    if recovered is not None:
        final["fields"]["budget"] = recovered
    return final


async def extract(client, text, trace, choice):
    """所有结果只写入待审核草稿；模型原答和校正字段分开计量。"""
    if choice.rule == "none":
        return await interpret(client, text, trace=trace, prompt=choice.prompt)

    def validate(result):
        original = declared_mandate(result)
        trace.update(raw=original["fields"], budget_state=result["slots"]["budget"]["state"],
                     start_state=result["slots"]["start"]["state"])
        return validate_with_rule(text, result, choice.rule)

    outcome = await checked(client, choice.prompt, {"text": text}, SCHEMA, validate)
    if outcome.value is not None and outcome.value["fields"] != trace["raw"]:
        outcome.attempts[-1]["repaired"] = ["fields"]
    return outcome


def live_hash(prompt, rule):
    return sha256((prompt + "\n" + rule).encode()).hexdigest()


@dataclass(frozen=True)
class LiveChoice(PromptChoice):
    rule: str = "none"

    @property
    def live_hash(self):
        return live_hash(self.prompt, self.rule)


class LiveManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    version: int = Field(alias="schema", ge=1, le=1)
    scene: Literal["mandate.extract"]
    environment: Literal["live"]
    binding: str
    generation: int = Field(ge=0)
    state: Literal["baseline", "canary", "stable", "rolled_back"]
    base_hash: str
    source_hash: str
    release_id: str
    stable_id: str
    extra: str = Field(max_length=240)
    stable_extra: str = Field(max_length=240)
    rule: str
    stable_rule: str
    percent: int
    expires_at: int
    model: str
    effort: str


class LiveRuntime:
    def __init__(self, url, token, binding, *, transport=None):
        if (not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", url)
                or int(url.rsplit(":", 1)[1]) > 65535 or not re.fullmatch(r"[a-f0-9]{64}", token)
                or not re.fullmatch(r"[a-f0-9]{20}", binding)):
            raise ValueError("正式绑定需要本机地址与专用只读凭据")
        self.url, self._token, self.binding = url, token, binding
        self._transport = transport
        self._lock = asyncio.Lock()
        self._generation, self._identity = -1, None

    def _validate(self, item):
        if (item.binding != self.binding or item.base_hash != BASE_HASH or item.source_hash != SOURCE_HASH
                or item.model != EVAL_MODEL or item.effort != EVAL_EFFORT
                or not 0 < item.expires_at - int(time.time()) <= 120):
            raise ValueError("清单绑定、模型、源码或时效不符")
        if item.rule not in _UNITS or item.stable_rule not in _UNITS:
            raise ValueError("未授权的正式规则")
        for extra, rule, receipt in ((item.extra, item.rule, item.release_id),
                                     (item.stable_extra, item.stable_rule, item.stable_id)):
            if live_hash(combine_prompt(extra), rule) != receipt:
                raise ValueError("正式提示包摘要不匹配")
        percentages = {"baseline": (0,), "rolled_back": (0,), "canary": (5, 25), "stable": (100,)}
        if (item.percent not in percentages[item.state]
                or item.state != "baseline" and item.generation == 0
                or item.state == "canary" and item.release_id == item.stable_id):
            raise ValueError("发布阶段与灰度比例不一致")
        # 只缓存已接受的高水位用于防止回退到旧清单，不缓存离线可执行的正式候选。
        identity = item.release_id, item.stable_id, item.state, item.percent
        if (item.generation < self._generation or
                item.generation == self._generation and identity != self._identity):
            raise ValueError("正式版本代次过旧或内容冲突")
        self._generation, self._identity = item.generation, identity
        return item

    async def refresh(self):
        # 心跳和实际决策仅携带场景与只读凭据；不发送用户、任务、输入或分桶。
        try:
            async with asyncio.timeout(1.5), self._lock:
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=0.75,
                                             transport=self._transport) as client:
                    url = self.url + "/v1/rsi/releases/active?scene=mandate.extract&environment=live"
                    async with client.stream("GET", url, headers={"Authorization": "Bearer " + self._token}) as reply:
                        if reply.status_code != 200:
                            return None
                        data = bytearray()
                        async for chunk in reply.aiter_bytes():
                            if len(chunk) + len(data) > 8192:
                                return None
                            data.extend(chunk)
                return self._validate(LiveManifest.model_validate_json(data))
        except (TimeoutError, ValueError, httpx.HTTPError):
            return None

    async def choose(self, task_id, model):
        if (model.provider, model.model, getattr(model, "reasoning_effort", None)) != (
                "codex", EVAL_MODEL, EVAL_EFFORT):
            return LiveChoice(arm="fallback")
        item = await self.refresh()
        if not item:
            return LiveChoice(arm="fallback")
        # 按同一任务与授权修订稳定分桶。非灰度流量及回滚后只用批准过的稳定包。
        if item.state == "canary" and int(task_id[:8], 16) % 100 < item.percent:
            return LiveChoice(combine_prompt(item.extra), item.generation, "canary", item.rule)
        return LiveChoice(combine_prompt(item.stable_extra), item.generation, "baseline", item.stable_rule)


@dataclass(frozen=True)
class LiveBinding:
    feedback: FeedbackConfig
    runtime: LiveRuntime
    model: object

    def __post_init__(self):
        if (self.feedback.origin != "live" or self.feedback.url != self.runtime.url
                or self.feedback.token == self.runtime._token):
            raise ValueError("正式反馈与运行时凭据必须独立")


def _strict_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("正式绑定配置含重复键")
    return data


def load_live():
    """未配置保持原行为；无效或错绑的显式配置不能悄悄切到其他项目或演示环境。"""
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("正式绑定配置不可读") from None
    try:
        with os.fdopen(fd, encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 8192):
                raise ValueError("正式绑定需为本机用户私有文件")
            data = json.load(stream, object_pairs_hook=_strict_object)
        if (not isinstance(data, dict) or type(data.get("enabled")) is not bool
                or type(data.get("schema")) is not int or data["schema"] != 1):
            raise ValueError("正式绑定开关不合法")
        if not data["enabled"]:
            return None
        if (set(data) != {"schema", "enabled", "binding", "url", "write_token_file", "read_token_file",
                          "model", "effort"} or (data["model"], data["effort"]) != (EVAL_MODEL, EVAL_EFFORT)):
            raise ValueError("正式绑定字段或模型档位不匹配")
        key = data["binding"]
        write, read = Path(data["write_token_file"]), Path(data["read_token_file"])
        if write.name != f"{key}.live.token" or read.name != f"{key}.live.read.token":
            raise ValueError("读写凭据与正式绑定不符")
        token = private_token(write)
        if not re.fullmatch(r"[a-f0-9]{64}", token):
            raise ValueError("写凭据格式不符")
        feedback = FeedbackConfig(data["url"], token, "live")
        runtime = LiveRuntime(data["url"], private_token(read), key)
        return LiveBinding(feedback, runtime, evaluation_client())
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("请检查正式 GPRSI 绑定的字段、权限和独立读写凭据") from None


@asynccontextmanager
async def running(store, live):
    """每个 API 进程只启动一对发送器和只读心跳；挂载子应用时由外层统一托管。"""
    async def heartbeat():
        while True:
            await live.runtime.refresh()
            await asyncio.sleep(30)

    async with sender(store, live.feedback):
        task = asyncio.create_task(heartbeat())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        raise SystemExit("仅接受 --check 检查本机配置")
    try:
        print("enabled" if load_live() else "disabled")
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
