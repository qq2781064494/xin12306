"""只读拉取同行委托提示包。仅用于显式配置的本机演示，禁止下发脚本和业务动作。"""

import asyncio
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import time
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .feedback import private_token
from .interpret import PROMPT
from .prompt_fragments import valid_extra
from .providers import EVAL_EFFORT, EVAL_MODEL


def combine_prompt(delta):
    # 实验与运行时共享同一拼接和枚举校验；发布包不能替换原提示、输出结构或授权要求。
    if delta == "":
        return PROMPT
    if not valid_extra(delta):
        raise ValueError("提示片段不在同行已批准的语义范围内")
    return PROMPT + "\n" + delta


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


BASE_HASH = _sha(PROMPT)


@dataclass(frozen=True)
class PromptChoice:
    prompt: str = PROMPT
    generation: int = 0
    arm: Literal["baseline", "canary", "fallback"] = "baseline"

    @property
    def prompt_hash(self):
        return _sha(self.prompt)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    version: int = Field(alias="schema", ge=1, le=1)
    scene: Literal["mandate.extract"]
    environment: Literal["demo"]
    binding: str
    generation: int = Field(ge=0)
    state: Literal["baseline", "canary", "rolled_back"]
    base_hash: str
    release_id: str
    extra: str = Field(max_length=240)
    percent: int
    expires_at: int
    model: str
    effort: str


class PromptRuntime:
    """针对同一 GPRSI 绑定的进程内缓存，保留已接受的最高代次，切回内置也禁止旧包复活。"""

    def __init__(self, url, token, binding, *, transport=None):
        if (not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", url)
                or int(url.rsplit(":", 1)[1]) > 65535 or not re.fullmatch(r"[a-f0-9]{64}", token)
                or not re.fullmatch(r"[a-f0-9]{20}", binding)):
            raise ValueError("提示运行时需要本机地址、绑定标识与专用只读凭据")
        self.url, self._token, self.binding = url, token, binding
        self._transport = transport
        self._lock = asyncio.Lock()
        self._cached = None
        self._generation, self._identity = -1, None

    @classmethod
    def from_env(cls, feedback):
        path = os.getenv("GPRSI_RELEASE_TOKEN_FILE")
        if not path or not feedback or feedback.origin != "demo":
            return None
        match = re.fullmatch(r"([a-f0-9]{20})\.read\.token", Path(path).name)
        if not match:
            raise ValueError("运行时只读凭据应为 <绑定编号>.read.token")
        runtime = cls(feedback.url, private_token(path), match[1])
        runtime.verify_config(feedback)
        return runtime

    def verify_config(self, feedback):
        if (not feedback or feedback.origin != "demo" or feedback.url != self.url
                or feedback.token == self._token):
            raise ValueError("演示提示必须与独立的本机反馈通道成对配置")

    async def _fetch(self):
        # 回环地址不能经 HTTP 代理或重定向；只有只读凭据和固定场景参数离开业务进程。
        async with httpx.AsyncClient(trust_env=False, timeout=0.75, follow_redirects=False,
                                     transport=self._transport) as client:
            url = self.url + "/v1/rsi/releases/active?scene=mandate.extract&environment=demo"
            async with client.stream("GET", url, headers={"Authorization": "Bearer " + self._token}) as response:
                if response.status_code >= 500:
                    raise httpx.ReadError("提示服务暂不可用")
                if response.status_code != 200:
                    raise ValueError("读取提示包未获授权")
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > 8192:
                        raise ValueError("提示包过大")
                    raw.extend(chunk)
        return Manifest.model_validate_json(raw)

    def _accept(self, item):
        now = int(time.time())
        if (item.binding != self.binding or item.base_hash != BASE_HASH
                or item.model != EVAL_MODEL or item.effort != EVAL_EFFORT
                or not now < item.expires_at <= now + 120):
            raise ValueError("提示包与当前运行环境不匹配或已过期")
        if item.state == "canary":
            if item.percent not in (5, 25) or not item.extra or item.generation == 0:
                raise ValueError("未批准的灰度范围")
        elif item.percent != 0 or item.extra:
            raise ValueError("回滚或基线不能夹带补充提示")
        if item.release_id != _sha(combine_prompt(item.extra)):
            raise ValueError("提示指纹不匹配")
        # 同一代只允许续期；扩大灰度、切换候选、回滚必须获得新的发布代次。
        identity = item.release_id, item.percent, item.state
        if (item.generation < self._generation or
                (item.generation == self._generation and identity != self._identity)):
            raise ValueError("发布代次过旧或内容冲突")
        self._generation, self._identity = item.generation, identity
        self._cached = item

    async def choose(self, task_id, model):
        if (model.provider, model.model, getattr(model, "reasoning_effort", None)) != (
                "codex", EVAL_MODEL, EVAL_EFFORT):
            return PromptChoice(arm="fallback")
        # 不按请求随机；同一任务在灰度放量前后保留稳定分桶。一次请求只读取一次不可变决策。
        bucket = int(task_id[:8], 16) % 100
        async with self._lock:
            try:
                async with asyncio.timeout(1):
                    self._accept(await self._fetch())
            except (TimeoutError, httpx.TransportError):
                # 只有网络暂时中断可沿用仍有效的旧包。明确撤权、非法内容一律立即清空。
                pass
            except (ValueError, httpx.HTTPError):
                self._cached = None
            item = self._cached
            if item is None or item.expires_at <= time.time():
                self._cached = None
                return PromptChoice(arm="fallback")
            if bucket < item.percent:
                return PromptChoice(combine_prompt(item.extra), item.generation, "canary")
            return PromptChoice(generation=item.generation)
