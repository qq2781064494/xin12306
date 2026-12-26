"""L1 claim 冲突与自动裁决结果。"""

from datetime import datetime

from sqlalchemy import DateTime, Float, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MemoryConflict(Base):
    """保存冲突关系，即使胜者已经确定也保留审计记录。"""

    __tablename__ = "memory_conflicts"
    __table_args__ = (
        UniqueConstraint("conflict_key", name="uq_memory_conflict_key"),
        Index("ix_memory_conflicts_user_id", "user_id"),
        Index("ix_memory_conflicts_left_memory_id", "left_memory_id"),
        Index("ix_memory_conflicts_right_memory_id", "right_memory_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conflict_key: Mapped[str] = mapped_column(String(255), nullable=False)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    left_memory_id: Mapped[int] = mapped_column(Integer, nullable=False)
    right_memory_id: Mapped[int] = mapped_column(Integer, nullable=False)
    relation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    winner_memory_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    loser_memory_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    detector: Mapped[str] = mapped_column(String(64), nullable=False, server_default="rule")
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="resolved")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), server_default=func.now(), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
