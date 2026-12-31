"""向量索引服务：负责切块、向量化、Milvus 写入检索与 SQL 回表映射。

这里所有写入 Milvus 的对象都只是“派生表示”或“检索副本”：
- `conversation_chunk` 来自事件真源切块
- `conversation_summary` 来自长文本摘要
- `memory/scenario/persona` 来自语义层对象

真正的事实真源仍然在 MySQL：
- 文本事件真源：`memory_events`
- 文件附件真源：sandbox 中的真实文件
"""

from __future__ import annotations

import hashlib
import ssl
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.db.models.event import MemoryEvent
from app.db.models.event_chunk import EventChunk
from app.db.models.memory import Memory
from app.db.models.persona import Persona
from app.db.models.scenario import Scenario
from app.integrations.embedding import get_embedding_client
from app.integrations.milvus import get_milvus_index
from app.memo.types import EmbeddingResult, VectorDocType, VectorDocument, VectorSearchHit


MAX_EVENT_CHUNK_CHARS = 500


def _content_hash(content: str) -> str:
    """对正文做稳定哈希，便于 Milvus metadata 与 SQL 真文内容对齐。"""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _event_role_label(event: MemoryEvent) -> str:
    """把事件类型映射成更稳定的角色标签，便于 recall 展示。"""
    if event.event_type == "user_message":
        return "user"
    if event.event_type == "assistant_message":
        return "assistant"
    return event.source or event.actor or "event"


def chunk_text_content(
    content: str,
    *,
    chunk_size: int = MAX_EVENT_CHUNK_CHARS,
) -> list[dict[str, Any]]:
    """把一段文本按固定窗口切成稳定 chunk 数据。"""
    normalized = content.strip()
    if not normalized:
        return []
    if len(normalized) <= chunk_size:
        # 短文本保持单块，避免无意义切分导致 recall 时命中粒度过碎。
        return [
            {
                "chunk_index": 0,
                "content": normalized,
                "content_hash": _content_hash(normalized),
                "source_span": {"start": 0, "end": len(normalized)},
            }
        ]
    chunks: list[dict[str, Any]] = []
    for index, start in enumerate(range(0, len(normalized), chunk_size)):
        chunk_text = normalized[start : start + chunk_size]
        # source_span 记录每个派生块对应原文的字符区间，后续回表解释更容易定位。
        chunks.append(
            {
                "chunk_index": index,
                "content": chunk_text,
                "content_hash": _content_hash(chunk_text),
                "source_span": {"start": start, "end": start + len(chunk_text)},
            }
        )
    return chunks


def build_raw_event_chunks(event: MemoryEvent) -> list[dict[str, Any]]:
    """从事件真源生成 raw chunk 派生表示。"""
    content = (event.content_text or "").strip()
    if not content:
        return []
    return chunk_text_content(content, chunk_size=MAX_EVENT_CHUNK_CHARS)


def build_summary_event_chunks(event: MemoryEvent) -> list[dict[str, Any]]:
    """从事件摘要生成 summary chunk 派生表示。"""
    summary_text = (event.summary_text or "").strip()
    if not summary_text:
        return []
    return chunk_text_content(summary_text, chunk_size=MAX_EVENT_CHUNK_CHARS)


class _EmbeddingRow(BaseModel):
    # 解析时拒绝布尔值、数字字符串和非有限值，以免写入无效向量。
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    index: int | None = None
    embedding: list[float] = Field(min_length=1)


class _EmbeddingBatch(BaseModel):
    data: list[_EmbeddingRow]
    model: str | None = None


async def embed_text(text: str) -> EmbeddingResult:
    """单条查询与建索引复用同一套响应校验，单条仍发送字符串。"""
    vectors, model = await embed_texts([text])
    return EmbeddingResult(vector=vectors[0], model=model)


async def embed_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    """同一批只创建一个客户端，全部校验成功才交给索引。"""
    if not texts:
        return [], ""
    import httpx

    config = get_embedding_client()
    url = f"{config.base_url.rstrip('/')}/embeddings"
    headers = {"Authorization": f"Bearer {config.api_key}"}
    vectors: list[list[float]] = []
    model = ""
    # 本机明文 HTTP 无需每次加载系统根证书；空信任库仍校验证书，HTTPS 保持原有配置。
    endpoint = httpx.URL(url)
    local = endpoint.scheme == "http" and endpoint.host in {"localhost", "127.0.0.1", "::1"}
    async with httpx.AsyncClient(timeout=config.timeout_seconds, trust_env=not local,
                                 verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT) if local else True) as client:
        for start in range(0, len(texts), config.batch_size):
            group = texts[start:start + config.batch_size]
            response = await client.post(url, headers=headers, json={
                "model": config.model, "input": group if len(group) > 1 else group[0],
            })
            response.raise_for_status()
            # 只复用传输连接，不能把上一次响应的 Cookie 带给后一批。
            client.cookies.clear()
            try:
                payload = _EmbeddingBatch.model_validate_json(response.content)
            except ValidationError:
                # 错误信息不包含上游数据。
                raise ValueError("embedding 接口响应格式错误") from None
            returned = payload.model or config.model
            if vectors and returned != model:
                raise ValueError("同批向量的模型不一致")
            model = returned
            if len(payload.data) != len(group):
                raise ValueError("embedding 接口返回的 data 条数不匹配")
            # 每个子批从零编号。单条兼容旧服务省略 index；多条不能猜测顺序。
            ordered: list[list[float]] = [[] for _ in group]
            for row in payload.data:
                index = 0 if len(group) == 1 and "index" not in row.model_fields_set else row.index
                if index is None or not 0 <= index < len(group) or ordered[index]:
                    raise ValueError("embedding 响应编号缺失、重复或越界")
                ordered[index] = row.embedding
            vectors.extend(ordered)
    if any(len(vector) != len(vectors[0]) for vector in vectors):
        raise ValueError("同批向量维度不一致")
    return vectors, model


def _stable_document(
    row: Memory | Scenario | Persona, kind: VectorDocType, content: str, model: str,
) -> VectorDocument:
    # L1/L2 保留会话；L3 属于用户整体。哈希必须覆盖实际发送的正文（含场景前缀）。
    return VectorDocument(
        doc_id=f"{kind}:{row.id}", doc_type=kind, sql_id=row.id, event_id=None,
        user_id=row.user_id, session_id=None if kind == "persona" else row.session_id,
        content=content, chunk_index=0, role=None,
        created_at=row.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        content_hash=_content_hash(content), embedding_model=model,
    )


def build_vector_document_for_memory(memory: Memory, embedding_model: str) -> VectorDocument:
    """把一条 L1 记忆转换成可写入向量库的文档对象。"""
    content = memory.content
    if getattr(memory, "scene_hint", None):
        # scene_hint 一并写入向量文本，能让后续搜索更容易命中同主题长期记忆簇。
        content = f"[scene_hint] {memory.scene_hint}\n{content}"
    return _stable_document(memory, "memory", content, embedding_model)


def build_vector_document_for_scenario(scenario: Scenario, embedding_model: str) -> VectorDocument:
    """把一条 L2 场景转换成可写入向量库的文档对象。"""
    content = (
        f"[scenario_type] {getattr(scenario, 'scenario_type', 'general') or 'general'}\n"
        f"[heat] {getattr(scenario, 'heat', 1) or 1}\n"
        f"[evidence_count] {getattr(scenario, 'evidence_count', 0) or 0}\n"
        f"{scenario.title}\n{scenario.summary}"
    )
    return _stable_document(scenario, "scenario", content, embedding_model)


def build_vector_document_for_persona(persona: Persona, embedding_model: str) -> VectorDocument:
    """把当前生效的 persona 转换成可写入向量库的文档对象。"""
    return _stable_document(persona, "persona", persona.content, embedding_model)


def _event_documents(
    event: MemoryEvent, embedding_model: str, chunk_rows: list[EventChunk] | None, *, summary: bool,
) -> Iterator[VectorDocument]:
    # 空列表表示确实没有持久化块；只有未传入行时才能从原文或摘要重新切分。
    if chunk_rows is None:
        chunks = build_summary_event_chunks(event) if summary else build_raw_event_chunks(event)
        data = ((c["chunk_index"], c["content"], c["content_hash"]) for c in chunks)
    else:
        data = ((c.chunk_index, c.content, c.content_hash) for c in chunk_rows)
    prefix, kind = ("event_summary", "conversation_summary") if summary else ("event_chunk", "conversation_chunk")
    for index, content, digest in data:
        yield VectorDocument(
            doc_id=f"{prefix}:{event.id}:{index}", doc_type=kind, sql_id=event.id,
            event_id=event.event_id, user_id=event.user_id, session_id=event.session_id,
            content=content, chunk_index=index, role=_event_role_label(event),
            created_at=event.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            content_hash=digest, embedding_model=embedding_model,
        )


def build_vector_documents_for_event(
    event: MemoryEvent, embedding_model: str, *, chunk_rows: list[EventChunk] | None = None,
) -> list[VectorDocument]:
    return list(_event_documents(event, embedding_model, chunk_rows, summary=False))


def build_vector_documents_for_event_summary(
    event: MemoryEvent, embedding_model: str, *, chunk_rows: list[EventChunk] | None = None,
) -> list[VectorDocument]:
    return list(_event_documents(event, embedding_model, chunk_rows, summary=True))


def build_vector_document_for_event_summary(event: MemoryEvent, embedding_model: str) -> VectorDocument | None:
    """兼容旧调用，只返回首个摘要块。"""
    return next(_event_documents(event, embedding_model, None, summary=True), None)


def _upsert_keyword_documents(documents: list[VectorDocument]) -> None:
    """延迟导入 BM25 索引，避免 app.memo 包初始化时形成循环依赖。"""
    from app.integrations.keyword_index import upsert_documents as keyword_upsert_documents

    keyword_upsert_documents(documents)


async def upsert_documents(documents: list[VectorDocument]) -> None:
    """对一批向量文档做 embedding 后写入 Milvus。"""
    if not documents:
        # 空批次直接返回，避免产生无意义的 embedding 请求。
        return
    # 先统一做 embedding，再批量 upsert，避免每条文档各自写索引导致吞吐和一致性都变差。
    vectors, embedding_model = await embed_texts([document.content for document in documents])
    # 只替换模型名，原文和索引的身份、位置、有效状态都保留。
    normalized_documents = [replace(doc, embedding_model=embedding_model) for doc in documents]
    get_milvus_index().upsert_documents(normalized_documents, vectors)
    # BM25 是独立关键词检索副本，复用同一批文档元数据，便于 reindex 一次同步两条 lane。
    _upsert_keyword_documents(normalized_documents)


async def search_vectors(
    query: str,
    *,
    user_id: str,
    session_id: str | None,
    limit_by_type: dict[str, int] | None = None,
    top_k: int = 12,
) -> list[VectorSearchHit]:
    """把查询向量化后在 Milvus 检索。"""
    embedding = await embed_text(query)
    # 这里只负责召回候选，不负责最终上下文拼装；层级裁剪仍留给 recall.py。
    # recall 主搜索总是跨 persona/scenario/memory/summary/raw chunk 多层一起查，
    # 再由 recall.py 负责按路由、预算和证据需求做后续裁剪。
    return get_milvus_index().search(
        embedding.vector,
        doc_types=["persona", "scenario", "memory", "conversation_summary", "conversation_chunk"],
        user_id=user_id,
        session_id=session_id,
        limit_by_type=limit_by_type,
        top_k=top_k,
    )


async def search_similar_documents(
    content: str,
    *,
    doc_type: str,
    user_id: str,
    session_id: str | None = None,
    top_k: int = 5,
) -> list[VectorSearchHit]:
    """用于向量判重的局部搜索。"""
    embedding = await embed_text(content)
    # 判重和 recall 的目标不同：这里追求“是否已有近义副本”，不是“给模型组上下文”。
    # 判重只在单一 doc_type 内比较，避免 persona 和 scenario 这类不同层语义互相污染。
    return get_milvus_index().search(
        embedding.vector,
        doc_types=[doc_type],
        user_id=user_id,
        session_id=session_id,
        limit_by_type={doc_type: top_k},
        top_k=top_k,
    )
