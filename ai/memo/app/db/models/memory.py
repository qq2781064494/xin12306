"""结构化记忆表模型。"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, Index, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Memory(Base):
    """存储从对话中提取出的长期可复用记忆。"""
    __tablename__ = "memories"
    __table_args__ = (
        Index("ix_memories_session_id", "session_id"),
        Index("ix_memories_user_id", "user_id"),
        Index("ix_memories_memory_type", "memory_type"),
        # MySQL utf8mb4 下组合索引不能超过 3072 bytes；scope 仍由 SQL 过滤，
        # 索引保留前四个高选择性字段即可覆盖冲突候选扫描。
        Index("ix_memories_claim_lookup", "user_id", "memory_type", "claim_subject", "claim_predicate"),
        Index("ix_memories_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # session_id 允许为空，因为一些长期记忆在归档后会脱离单一会话继续长期存在。
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    memory_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # content 是 L1 原子记忆表达，不要求保留对话口语形态，而强调可复用和可检索。
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # L1 阶段先给 atom 标一个“可能属于哪个长期场景”的提示，L2 会优先按它归并。
    scene_hint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scene_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # priority/source_refs 共同决定这条记忆的保留价值和可追溯性。
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    source_refs: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSON, nullable=True)
    # claim 字段把可比较的语义从自然语言中抽出来，供冲突候选生成和图查询使用。
    claim_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claim_predicate: Mapped[str | None] = mapped_column(String(128), nullable=True)
    claim_object: Mapped[str | None] = mapped_column(String(512), nullable=True)
    claim_polarity: Mapped[str | None] = mapped_column(String(32), nullable=True)
    claim_scope: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claim_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")
    superseded_by_memory_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding_status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
