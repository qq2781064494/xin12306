"""不可变 L2 场景版本。"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, JSON, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ScenarioVersion(Base):
    """保存每次 L2 创建、更新、合并和回滚后的完整快照。"""

    __tablename__ = "scenario_versions"
    __table_args__ = (
        UniqueConstraint("scenario_id", "version", name="uq_scenario_version"),
        Index("ix_scenario_versions_user_id", "user_id"),
        Index("ix_scenario_versions_scenario_id", "scenario_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    scenario_id: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    source_memory_ids: Mapped[list[int] | dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    scenario_type: Mapped[str] = mapped_column(String(64), nullable=False, server_default="general")
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False, server_default="create")
    operation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), server_default=func.now(), nullable=False)
