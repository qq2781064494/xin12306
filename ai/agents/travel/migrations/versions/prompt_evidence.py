"""接驳出发站校验只在业务库完成，历史事件不回填。"""

from alembic import op
import sqlalchemy as sa

revision = "0003_prompt_evidence"
down_revision = "0002_feedback"


def upgrade():
    op.add_column("agent_feedback_outbox", sa.Column("start_proof", sa.String(64), nullable=True))
