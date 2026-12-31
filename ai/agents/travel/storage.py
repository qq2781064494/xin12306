"""MySQL 5.7 与本地 SQLite 共用的事务、去重收据、事件流和租约队列。"""

from contextlib import contextmanager
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from .common import digest, require
from .wakeup import notify

schema = sa.MetaData()
key = sa.String(64)
# 一个旅行最多五人。短事务锁住这份聚合；正文、委托、版本、依赖和操作都用稳定 ID 索引。
trips = sa.Table("agent_trip", schema, sa.Column("id", key, primary_key=True),
                 sa.Column("state", sa.JSON, nullable=False))
members = sa.Table("agent_member", schema, sa.Column("subject", key, primary_key=True),
                   sa.Column("trip", key, primary_key=True), sa.Column("member", key, nullable=False))
links = sa.Table("agent_resource", schema, sa.Column("id", key, primary_key=True),
                 sa.Column("trip", key, nullable=False))
receipts = sa.Table("agent_receipt", schema, sa.Column("subject", key, primary_key=True),
                    sa.Column("operation", key, primary_key=True), sa.Column("fingerprint", key),
                    sa.Column("result", sa.JSON))
events = sa.Table("agent_event", schema, sa.Column("trip", key, primary_key=True),
                  sa.Column("seq", sa.BigInteger, primary_key=True), sa.Column("at", sa.BigInteger),
                  sa.Column("message", sa.String(256)), sa.Column("audience", sa.JSON))
# 站内待发箱即收件箱，和事件原子写入；无需依赖一个外部消息代理才可交付。
inbox = sa.Table("agent_inbox", schema, sa.Column("member", key, primary_key=True),
                 sa.Column("trip", key, primary_key=True), sa.Column("seq", sa.BigInteger, primary_key=True),
                 sa.Column("seen", sa.Boolean, nullable=False, default=False))
jobs = sa.Table("agent_work", schema, sa.Column("id", key, primary_key=True),
                sa.Column("trip", key, index=True), sa.Column("scope", key),
                sa.Column("kind", sa.String(24)), sa.Column("target", key),
                sa.Column("due", sa.BigInteger, nullable=False), sa.Column("until", sa.BigInteger, nullable=False),
                sa.Column("epoch", sa.Integer, nullable=False), sa.Column("revision", sa.Integer, nullable=False),
                sa.Column("owner", key), sa.Column("attempts", sa.Integer, nullable=False),
                sa.Index("ix_work_due", "due", "id"), sa.Index("ix_work_lease", "until", "id"))

# 与会员可见的事件流分开；草稿的脱敏事件在投递后仍短期保留以核验保存所引用的来源。
feedback_outbox = sa.Table(
    "agent_feedback_outbox", schema,
    sa.Column("id", key, primary_key=True), sa.Column("binding", key, nullable=False),
    sa.Column("draft", key, unique=True), sa.Column("payload", sa.JSON, nullable=False),
    # 按草稿加盐的站名校验值只留在本机；发送器只序列化 payload。
    sa.Column("start_proof", key),
    sa.Column("created", sa.BigInteger, nullable=False), sa.Column("due", sa.BigInteger, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False), sa.Column("state", sa.String(12), nullable=False),
    sa.Index("ix_feedback_due", "binding", "state", "due"), sa.Index("ix_feedback_created", "created"))


@dataclass(frozen=True)
class Lease:
    id: str
    trip: str
    scope: str
    kind: str
    target: str
    revision: int
    epoch: int
    owner: str
    attempts: int


class Tx:
    def __init__(self, db, conn):
        self.db, self.conn = db, conn
        self.now = db.time(conn)
        self.local_planning = False
        self.wake = False

    def load(self, resource):
        trip = self.conn.scalar(sa.select(links.c.trip).where(links.c.id == resource))
        require(trip)
        row = self.conn.scalar(sa.select(trips.c.state).where(trips.c.id == trip).with_for_update())
        require(row)
        self.now = self.db.time(self.conn)
        return row

    def save(self, trip):
        self.conn.execute(trips.update().where(trips.c.id == trip["id"]).values(state=trip))

    def receipt(self, subject, operation, payload):
        where = (receipts.c.subject == subject) & (receipts.c.operation == operation)
        record = self.conn.execute(sa.select(receipts).where(where)).first()
        if record:
            require(record.fingerprint == digest(payload), "操作号已用于其他内容", 409)
            return record.result

    def link(self, trip, resource):
        self.conn.execute(links.insert().values(trip=trip["id"], id=resource))

    def emit(self, trip, message, audience=None):
        audience = sorted(set(audience if audience is not None else trip["members"]))
        trip["seq"] += 1
        self.conn.execute(events.insert().values(trip=trip["id"], seq=trip["seq"], at=self.now,
                                                message=message, audience=audience))
        if audience:
            self.conn.execute(inbox.insert(), [dict(member=m, trip=trip["id"], seq=trip["seq"]) for m in audience])

    def schedule(self, trip, scope, kind, target="", due=None, attempts=0):
        # 本机规划只有行程与委托，不创建永远无人执行的查票或求解任务。
        if self.local_planning:
            return
        # 键相同的运行中任务不抢租约。增加输入代次，旧 Worker 只能让出，不能删掉这次唤醒。
        jid = digest([trip["id"], scope["id"], kind, target])
        current = self.conn.execute(sa.select(jobs).where(jobs.c.id == jid).with_for_update()).first()
        due = self.now if due is None else due
        self.wake |= due <= self.now
        if current:
            self.conn.execute(jobs.update().where(jobs.c.id == jid).values(
                due=due if current.owner else min(current.due, due),
                revision=current.revision + 1, attempts=attempts))
        else:
            self.conn.execute(jobs.insert().values(id=jid, trip=trip["id"], scope=scope["id"],
                              kind=kind, target=target, due=due, until=0, revision=1, epoch=0, attempts=attempts))

    def cancel(self, scope, kind, target=None):
        where = (jobs.c.scope == scope["id"]) & (jobs.c.kind == kind)
        if target is not None:
            where &= jobs.c.target == target
        self.conn.execute(jobs.delete().where(where))

    def settle(self, lease):
        # 先锁旅行再锁工作，所有写入统一顺序。租约丢失不能写入任何业务计算结果。
        row = self.conn.execute(sa.select(jobs).where(jobs.c.id == lease.id).with_for_update()).first()
        if not row or row.epoch != lease.epoch or row.owner != lease.owner or row.until <= self.db.time(self.conn):
            return False
        if row.revision != lease.revision:
            self.conn.execute(jobs.update().where(jobs.c.id == lease.id).values(owner=None, until=0))
            # 新输入提交时旧租约可能仍被占用。放弃旧结果后，再提示一次刚刚可领取的任务。
            self.wake |= row.due <= self.now
            return False
        self.conn.execute(jobs.delete().where(jobs.c.id == lease.id))
        return True


class Store:
    def __init__(self, url, clock=None, lease_seconds=60, *, wake_path=None):
        self.engine = sa.create_engine(url, pool_pre_ping=True, hide_parameters=True)
        self.wake_path = wake_path
        self.sqlite = self.engine.dialect.name == "sqlite"
        self.clock, self.lease_seconds = clock, lease_seconds

    def time(self, conn):
        if self.clock:
            return int(self.clock())
        func = sa.func.unixepoch() if self.sqlite else sa.func.unix_timestamp()
        return int(conn.scalar(sa.select(func)))

    @contextmanager
    def transaction(self):
        with self.engine.begin() as conn:
            # SQLite 没有 SELECT FOR UPDATE，预先取得写锁保证离线回放有相同串行化语义。
            if self.sqlite:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            tx = Tx(self, conn)
            yield tx
        # 连接已提交并归还；同事务多个立即任务只发一次，异常回滚不会走到这里。
        if tx.wake:
            notify(self.wake_path)

    def command(self, subject, operation, payload, apply):
        fingerprint = digest(payload)
        with self.transaction() as tx:
            # 先占收据，唯一键并发碰撞只回滚本次占位；失败的业务操作整笔回滚。
            match = (receipts.c.subject == subject) & (receipts.c.operation == operation)
            try:
                with tx.conn.begin_nested():
                    tx.conn.execute(receipts.insert().values(subject=subject, operation=operation,
                                                            fingerprint=fingerprint))
            except IntegrityError:
                old = tx.conn.execute(sa.select(receipts).where(match).with_for_update()).one()
                require(old.fingerprint == fingerprint, "操作号已用于其他内容", 409)
                return old.result
            result = apply(tx)
            tx.conn.execute(receipts.update().where(match).values(result=result))
            return result

    def claim(self, owner):
        with self.transaction() as tx:
            ready = (jobs.c.due <= tx.now) & (jobs.c.until <= tx.now)
            candidates = tx.conn.execute(sa.select(jobs).where(ready).order_by(jobs.c.due, jobs.c.id).limit(50)).all()
            for row in candidates:
                match = ready & (jobs.c.id == row.id) & (jobs.c.epoch == row.epoch) & (jobs.c.revision == row.revision)
                changed = tx.conn.execute(jobs.update().where(match).values(
                    owner=owner, until=tx.now + self.lease_seconds, epoch=row.epoch + 1))
                if changed.rowcount == 1:
                    return Lease(row.id, row.trip, row.scope, row.kind, row.target, row.revision,
                                 row.epoch + 1, owner, row.attempts)
        return None

    def renew(self, lease):
        with self.transaction() as tx:
            match = ((jobs.c.id == lease.id) & (jobs.c.owner == lease.owner) &
                     (jobs.c.epoch == lease.epoch) & (jobs.c.until > tx.now))
            return tx.conn.execute(jobs.update().where(match).values(until=tx.now + self.lease_seconds)).rowcount == 1
