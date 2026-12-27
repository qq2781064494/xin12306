"""每次唤醒的共享预算。并行成员共享同一个计数器，各个任务之间不共享。"""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .common import uid

_ACTIVE = ContextVar("travel_call_budget", default=None)


@dataclass
class Budget:
    model_limit: int = 10
    mcp_limit: int = 10
    token_limit: int = 150000
    context_bytes: int = 32768
    seconds: int = 180
    trace: str = field(default_factory=uid)
    started: float = field(default_factory=time.monotonic)
    model_calls: int = 0
    tools: list = field(default_factory=list)
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    first_ms: int | None = None
    rejected: int = 0
    pending: int = 0
    schema_checks: int = 0
    schema_rejected: int = 0
    tool_errors: int = 0
    tool_timeouts: int = 0

    def remaining(self):
        return max(0, self.seconds - (time.monotonic() - self.started))

    def reserve_model(self, size):
        # CLI 自身也有固定输入开销；并发启动前为在途请求预留额度，返回后按实际 usage 核销。
        if (self.model_calls >= self.model_limit or size > self.context_bytes or self.remaining() <= 0
                or self.input_tokens + self.output_tokens + (self.pending + 1) * 15000 > self.token_limit):
            self.rejected += 1
            return False
        self.model_calls += 1
        self.pending += 1
        return True

    def finish_model(self, reply):
        self.pending -= 1
        if reply is not None:
            self.input_tokens += reply.input_tokens or 0
            self.output_tokens += reply.output_tokens or 0
            self.cached_tokens += reply.cached_input_tokens or 0
            if self.first_ms is None:
                self.first_ms = round((time.monotonic() - self.started) * 1000)

    def reserve_tool(self, name):
        if len(self.tools) >= self.mcp_limit or self.remaining() <= 0:
            self.rejected += 1
            return False
        self.tools.append(name)
        return True

    def snapshot(self):
        return dict(trace=self.trace, elapsed_ms=round((time.monotonic() - self.started) * 1000),
                    first_ms=self.first_ms, model_calls=self.model_calls, input_tokens=self.input_tokens,
                    cached_tokens=self.cached_tokens, output_tokens=self.output_tokens,
                    schema_checks=self.schema_checks, schema_rejected=self.schema_rejected,
                    tool_errors=self.tool_errors, tool_timeouts=self.tool_timeouts,
                    mcp_calls=len(self.tools), tools=self.tools, rejected=self.rejected)


def current_budget():
    return _ACTIVE.get()


@contextmanager
def metered(**limits):
    budget = Budget(**limits)
    token = _ACTIVE.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE.reset(token)
