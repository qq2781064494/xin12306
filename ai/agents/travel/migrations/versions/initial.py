"""同行任务初始表；升级时添加新修订，保留本版的表结构。"""

import sqlalchemy as sa
from alembic import op

revision = "0001_travel"
down_revision = None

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


def upgrade():
    schema.create_all(op.get_bind())
