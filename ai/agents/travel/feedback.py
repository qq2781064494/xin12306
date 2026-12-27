"""GPRSI 业务反馈：事务内只入库，网络异常不影响同行委托。"""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import hmac
import logging
import os
from pathlib import Path
import re
import stat

import httpx
import sqlalchemy as sa

from .budget_evidence import budget_evidence
from .common import digest, uid
from .interpret import QUESTIONS
from .start_evidence import access_station
from .storage import feedback_outbox as box

log = logging.getLogger(__name__)
DRAFT_TTL = 86400
RETENTION = 7 * 86400


def private_token(path):
    """只读本机用户独占凭据。读发布清单和写反馈分别使用不同文件。"""
    if not Path(path).is_absolute():
        raise ValueError("GPRSI 凭据必须使用绝对路径")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="ascii") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError("GPRSI 凭据需为当前用户独占文件")
        return stream.read(514).strip()


@dataclass(frozen=True)
class FeedbackConfig:
    url: str
    token: str = field(repr=False)
    origin: str = "live"

    def __post_init__(self):
        # 本机服务使用专用写令牌；不向可配置的路径、远程地址或代理转交凭据。
        if (not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", self.url)
                or int(self.url.rsplit(":", 1)[1]) > 65535 or not re.fullmatch(r"[!-~]{16,512}", self.token)
                or self.origin not in ("live", "demo", "replay", "test")):
            raise ValueError("GPRSI 仅支持本机地址与独立反馈凭据")

    @classmethod
    def from_env(cls, origin="live"):
        url, path = os.getenv("GPRSI_FEEDBACK_URL"), os.getenv("GPRSI_FEEDBACK_TOKEN_FILE")
        if not url and not path:
            return None
        if not url or not path or not Path(path).is_absolute():
            raise ValueError("同时指定 GPRSI_FEEDBACK_URL 与 GPRSI_FEEDBACK_TOKEN_FILE 绝对路径")
        return cls(url.rstrip("/"), private_token(path), origin)

    def alias(self, *parts):
        # 令牌只参与本地伪名计算，不同绑定、环境与角色之间不能关联同一会员。
        return hmac.digest(self.token.encode(), digest([self.origin, *parts]).encode(), "sha256").hex()

    @property
    def binding(self):
        return self.alias("binding")


@lru_cache(maxsize=1)
def _sources():
    # 进程启动后版本固定；文件被替换时，正在运行的旧解释器不能冒充新基线。
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in ("interpret.py", "advisor.py", "budget_evidence.py", "start_evidence.py",
                         "prompt_runtime.py", "prompt_fragments.py")}


def identity(config, subject, tid, scope_id, revisions):
    actor = config.alias("actor", subject)
    return {"actor_id": actor, "task_id": config.alias("task", actor, tid, scope_id, revisions)}


def _fields(values):
    # 出发站仅上报有无，绝不传原文、引文、授权、会员信息或完整表单。
    return {k: bool(v) if k == "start" else v for k, v in values.items() if k in QUESTIONS}


def _enqueue(tx, config, event, draft=None, start_proof=None):
    event.update(schema=1, scene="mandate.extract", origin=config.origin,
                 at=datetime.fromtimestamp(tx.now, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    tx.conn.execute(box.insert().values(id=event["event_id"], binding=config.binding, draft=draft, start_proof=start_proof,
                                        payload=event, created=tx.now, due=tx.now, attempts=0, state="pending"))


def record_output(tx, config, owner, operation, model, outcome, text, trace, choice, *, entry=None):
    """成功时在 /interpret 的收据事务中生成 ID，失败时只写分类码。"""
    sources = _sources()
    # 失败请求也绑定实际使用的提示，而不是上报时重新查询可能已切换的发布指针。
    routing = dict(source_hash=sources["interpret.py"], prompt_hash=choice.prompt_hash,
                   arm=choice.arm, generation=choice.generation)
    if entry:
        # 渠道只作展示，不影响业务身份、授权和任务分桶。正式版本绑定实际执行的提示与金额规则。
        routing.update(live_hash=choice.live_hash, rule=choice.rule, entry=entry)
    release = digest([sources, model.provider, model.model, getattr(model, "reasoning_effort", None),
                      routing.get("live_hash", choice.prompt_hash)])
    event = dict(owner, release_id=release, event_id=uid(), turn_id=config.alias("turn", owner, operation)[:32],
                 attempt_id=uid())
    attempt = outcome.attempts[-1]
    if outcome.value is None:
        code = attempt.get("error", "")
        event.update(kind="output.failed", facts=dict(routing, code=code if re.fullmatch(
            r"[A-Z_]{1,48}", code) else "INVALID_OUTPUT"))
        # 失败时没有业务收据，重复提交同一操作也只计一次失败。
        event["event_id"] = config.alias("failure", event["turn_id"])[:32]
        if not tx.conn.scalar(sa.select(box.c.id).where(box.c.id == event["event_id"])):
            _enqueue(tx, config, event)
        return None
    draft_id = uid()
    facts = dict(routing, raw=_fields(trace["raw"]), checked=_fields(outcome.value["fields"]),
                 budget_state=trace["budget_state"], start_state=trace["start_state"])
    facts.update({k: attempt[k] for k in ("elapsed_ms", "input_tokens", "output_tokens")
                  if isinstance(attempt.get(k), int) and attempt[k] >= 0})
    if re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", model.model):
        facts["model"] = model.model
    evidence = budget_evidence(text)
    if evidence and facts["budget_state"] in ("VALUE", "ABSENT"):
        facts["evidence"] = evidence
    # 不向 GPRSI 发站名或可供枚举的站名摘要。校验码按草稿隔离，仅保留在业务库本地列。
    station = access_station(text)
    if station:
        facts["access_evidence"] = True
    proof = config.alias("station", draft_id, station) if station else None
    event.update(kind="output.shown", output_id=draft_id, facts=facts)
    _enqueue(tx, config, event, draft_id, proof)
    return draft_id


def record_saved(tx, config, owner, feedback, values, *, entry=None):
    """只将本人的当前有效草稿关联到成功保存；旧版、他人和过期引用都不影响本次保存。"""
    drafts = set(feedback.sources.values())
    latest = feedback.latest_draft_id or (next(iter(drafts)) if len(drafts) == 1 else None)
    if latest:
        drafts.add(latest)
    if not drafts:
        return
    events = tx.conn.execute(sa.select(box.c.payload, box.c.start_proof).where(
        box.c.binding == config.binding, box.c.draft.in_(drafts), box.c.created >= tx.now - DRAFT_TTL,
        box.c.state != "rejected"))
    for event, proof in events:
        if any(event[k] != v for k, v in owner.items()):
            continue
        output = event["output_id"]
        checked = event["facts"]["checked"]
        # 忽略等待期本人已编辑、前端没有实际应用的建议；允许补填模型遗漏的字段。
        selected = {k: values[k] for k, origin in feedback.sources.items()
                    if origin == output and k in QUESTIONS and (k not in checked or k in feedback.applied)}
        applied = sorted(set(selected).intersection(checked))
        facts = dict(saved=_fields(selected), applied_fields=applied, reason=feedback.reason)
        if entry:
            # 同一会员可以跨入口操作。保存渠道和原草稿渠道分别如实记录，不改变关联键。
            facts["entry"] = entry
        if proof and "start" in selected and hmac.compare_digest(
                proof, config.alias("station", output, selected["start"])):
            facts["start_verified"] = True
        if output == latest and feedback.rating:
            facts["rating"] = feedback.rating
        _enqueue(tx, config, dict(owner, kind="outcome.saved", event_id=uid(), target_output_id=output,
                                  release_id=event["release_id"], facts=facts))


def _claim(store, config):
    # 短租约采用 attempts 作为代次；即使进程半途退出，也将以原 event_id 重新发送。
    with store.transaction() as tx:
        tx.conn.execute(box.delete().where(box.c.created < tx.now - RETENTION))
        rows = tx.conn.execute(sa.select(box).where(
            box.c.binding == config.binding, box.c.state == "pending", box.c.due <= tx.now
        ).order_by(box.c.due, box.c.id).limit(32).with_for_update()).all()
        for row in rows:
            tx.conn.execute(box.update().where(box.c.id == row.id).values(due=tx.now + 30, attempts=row.attempts + 1))
        return rows


def _settle(store, rows, statuses):
    with store.transaction() as tx:
        for row in rows:
            status = statuses.get(row.id)
            # 回执缺失或传输失败必须重试；已拒绝的单条隔离，不阻塞后续任务。
            state = ("sent" if status in ("accepted", "duplicate") else
                     "rejected" if status == "rejected" else "pending")
            delay = min(900, 5 * 2 ** min(row.attempts, 8))
            tx.conn.execute(box.update().where(box.c.id == row.id, box.c.attempts == row.attempts + 1,
                                               box.c.state == "pending").values(state=state, due=tx.now + delay))


async def flush(store, config):
    """单批发送，返回本批获得成功回执的事件数；不向日志暴露内容与令牌。"""
    rows = await asyncio.to_thread(_claim, store, config)
    if not rows:
        return 0
    statuses = {}
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=5, follow_redirects=False) as client:
            reply = await client.post(config.url + "/v1/rsi/events:batch", json=[row.payload for row in rows],
                                      headers={"Authorization": "Bearer " + config.token})
            data = reply.raise_for_status().json()
        if isinstance(data, dict) and data.get("ok") is True and isinstance(data.get("receipts"), list):
            statuses = {r["event_id"]: r.get("status") for r in data["receipts"]
                        if isinstance(r, dict) and isinstance(r.get("event_id"), str)}
    except (httpx.HTTPError, ValueError):
        log.warning("GPRSI 反馈暂未送达，已安排重试")
    await asyncio.to_thread(_settle, store, rows, statuses)
    return sum(statuses.get(row.id) in ("accepted", "duplicate") for row in rows)


@asynccontextmanager
async def sender(store, config):
    async def loop():
        while True:
            try:
                await flush(store, config)
            except sa.exc.SQLAlchemyError:
                log.warning("反馈队列暂不可用，请核对 Agent 数据库迁移")
            await asyncio.sleep(3)

    if not config:
        yield
        return
    _sources()
    inspector = sa.inspect(store.engine)
    if not inspector.has_table(box.name) or "start_proof" not in {c["name"] for c in inspector.get_columns(box.name)}:
        raise RuntimeError("启用反馈前请先运行 python -m travel migrate")
    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
