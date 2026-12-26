"""为 Neo4j 血缘投影增加 claim、版本、冲突和 outbox 真源表。"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260807_0016"
down_revision = "20260706_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建 Neo4j 投影所需的 MySQL 真源结构。"""
    # claim 字段保留在 L1 真源里，避免冲突判断只能依赖 Neo4j 的派生副本。
    with op.batch_alter_table("memories") as batch:
        batch.add_column(sa.Column("claim_subject", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("claim_predicate", sa.String(length=128), nullable=True))
        batch.add_column(sa.Column("claim_object", sa.String(length=512), nullable=True))
        batch.add_column(sa.Column("claim_polarity", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("claim_scope", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("claim_confidence", sa.Float(), nullable=True))
        batch.add_column(sa.Column("status", sa.String(length=32), server_default="active", nullable=False))
        batch.add_column(sa.Column("superseded_by_memory_id", sa.Integer(), nullable=True))
        # 组合索引控制在 MySQL utf8mb4 的 3072 bytes 限制内，scope 由 SQL 继续过滤。
        batch.create_index("ix_memories_claim_lookup", ["user_id", "memory_type", "claim_subject", "claim_predicate"])
        batch.create_index("ix_memories_status", ["status"])

    with op.batch_alter_table("scenarios") as batch:
        batch.add_column(sa.Column("current_version", sa.Integer(), server_default="1", nullable=False))

    with op.batch_alter_table("personas") as batch:
        batch.add_column(sa.Column("source_scenario_version_ids", sa.JSON(), nullable=True))

    op.create_table(
        "memory_event_links",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("memory_id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("relation_type", sa.String(length=32), nullable=False),
        sa.Column("inferred", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=False), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("memory_id", "event_id", "relation_type", name="uq_memory_event_link"),
    )
    op.create_index("ix_memory_event_links_memory_id", "memory_event_links", ["memory_id"])
    op.create_index("ix_memory_event_links_event_id", "memory_event_links", ["event_id"])

    op.create_table(
        "scenario_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("scenario_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("source_memory_ids", sa.JSON(), nullable=True),
        sa.Column("scenario_type", sa.String(length=64), server_default="general", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="active", nullable=False),
        sa.Column("operation_type", sa.String(length=32), server_default="create", nullable=False),
        sa.Column("operation_id", sa.Integer(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=False), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scenario_id", "version", name="uq_scenario_version"),
    )
    op.create_index("ix_scenario_versions_user_id", "scenario_versions", ["user_id"])
    op.create_index("ix_scenario_versions_scenario_id", "scenario_versions", ["scenario_id"])

    op.create_table(
        "memory_conflicts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conflict_key", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("left_memory_id", sa.Integer(), nullable=False),
        sa.Column("right_memory_id", sa.Integer(), nullable=False),
        sa.Column("relation_type", sa.String(length=32), nullable=False),
        sa.Column("winner_memory_id", sa.Integer(), nullable=True),
        sa.Column("loser_memory_id", sa.Integer(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("detector", sa.String(length=64), server_default="rule", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="resolved", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=False), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=False), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conflict_key", name="uq_memory_conflict_key"),
    )
    op.create_index("ix_memory_conflicts_user_id", "memory_conflicts", ["user_id"])
    op.create_index("ix_memory_conflicts_left_memory_id", "memory_conflicts", ["left_memory_id"])
    op.create_index("ix_memory_conflicts_right_memory_id", "memory_conflicts", ["right_memory_id"])

    op.create_table(
        "graph_outbox",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_key", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("aggregate_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_id", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=False), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=False), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=False), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=False), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_key", name="uq_graph_outbox_event_key"),
    )
    op.create_index("ix_graph_outbox_status_next_retry", "graph_outbox", ["status", "next_retry_at"])
    op.create_index("ix_graph_outbox_user_id", "graph_outbox", ["user_id"])
    op.create_index("ix_graph_outbox_created_at", "graph_outbox", ["created_at"])


def downgrade() -> None:
    """删除 Neo4j 图投影结构；不会删除 Neo4j 外部数据库数据。"""
    op.drop_index("ix_graph_outbox_created_at", table_name="graph_outbox")
    op.drop_index("ix_graph_outbox_user_id", table_name="graph_outbox")
    op.drop_index("ix_graph_outbox_status_next_retry", table_name="graph_outbox")
    op.drop_table("graph_outbox")
    op.drop_index("ix_memory_conflicts_right_memory_id", table_name="memory_conflicts")
    op.drop_index("ix_memory_conflicts_left_memory_id", table_name="memory_conflicts")
    op.drop_index("ix_memory_conflicts_user_id", table_name="memory_conflicts")
    op.drop_table("memory_conflicts")
    op.drop_index("ix_scenario_versions_scenario_id", table_name="scenario_versions")
    op.drop_index("ix_scenario_versions_user_id", table_name="scenario_versions")
    op.drop_table("scenario_versions")
    op.drop_index("ix_memory_event_links_event_id", table_name="memory_event_links")
    op.drop_index("ix_memory_event_links_memory_id", table_name="memory_event_links")
    op.drop_table("memory_event_links")
    with op.batch_alter_table("personas") as batch:
        batch.drop_column("source_scenario_version_ids")
    with op.batch_alter_table("scenarios") as batch:
        batch.drop_column("current_version")
    with op.batch_alter_table("memories") as batch:
        batch.drop_index("ix_memories_status")
        batch.drop_index("ix_memories_claim_lookup")
        batch.drop_column("superseded_by_memory_id")
        batch.drop_column("status")
        batch.drop_column("claim_confidence")
        batch.drop_column("claim_scope")
        batch.drop_column("claim_polarity")
        batch.drop_column("claim_object")
        batch.drop_column("claim_predicate")
        batch.drop_column("claim_subject")
