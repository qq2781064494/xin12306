"""向量和关键词共用分层限额；调用者先截取全局 top_k。"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

# 两种索引会在 memo 包初始化时互相导入；限额函数只在类型检查时引用命中结构。
if TYPE_CHECKING:
    from app.memo.types import VectorSearchHit


def limit_hits_by_type(
    hits: list[VectorSearchHit],
    limit_by_type: dict[str, int] | None,
) -> list[VectorSearchHit]:
    """按 doc_type 单独限额，避免单类结果淹没其他层。"""
    if not limit_by_type:
        return hits
    grouped: dict[str, list[VectorSearchHit]] = defaultdict(list)
    for hit in hits:
        if len(grouped[hit.doc_type]) >= limit_by_type.get(hit.doc_type, 0):
            continue
        grouped[hit.doc_type].append(hit)
    ordered: list[VectorSearchHit] = []
    # 输出顺序固定为 persona -> scenario -> memory -> summary -> raw，
    # 这样 recall 主链和诊断输出都能保持稳定层优先的阅读顺序。
    for doc_type in ("persona", "scenario", "memory", "conversation_summary", "conversation_chunk"):
        ordered.extend(grouped.get(doc_type, []))
    return ordered
