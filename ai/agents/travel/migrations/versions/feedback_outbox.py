"""P0 使用反馈发件箱，与已保存的私人委托及操作收据共用事务。"""

from alembic import op
import sqlalchemy as sa

revision = "0002_feedback"
down_revision = "0001_travel"


def upgrade():
    # 固定本次迁移的字段，不随日后的运行时元数据变化。
    op.create_table(
        "agent_feedback_outbox",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("binding", sa.String(64), nullable=False),
        sa.Column("draft", sa.String(64), unique=True),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("created", sa.BigInteger, nullable=False),
        sa.Column("due", sa.BigInteger, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("state", sa.String(12), nullable=False))
    op.create_index("ix_feedback_due", "agent_feedback_outbox", ["binding", "state", "due"])
    op.create_index("ix_feedback_created", "agent_feedback_outbox", ["created"])
