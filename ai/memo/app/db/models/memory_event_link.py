"""L0 事件与 L1 记忆的显式证据关系。"""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MemoryEventLink(Base):
    """保存 produces/reinforces 两类 L0 -> L1 来源关系。"""

    __tablename__ = "memory_event_links"
    __table_args__ = (
        UniqueConstraint("memory_id", "event_id", "relation_type", name="uq_memory_event_link"),
        Index("ix_memory_event_links_memory_id", "memory_id"),
        Index("ix_memory_event_links_event_id", "event_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    memory_id: Mapped[int] = mapped_column(Integer, nullable=False)
    event_id: Mapped[int] = mapped_column(Integer, nullable=False)
    relation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    inferred: Mapped[bool] = mapped_column(nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), server_default=func.now(), nullable=False)
