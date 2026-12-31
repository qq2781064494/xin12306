"""本地 BM25 关键词索引：为 recall keyword lane 提供独立检索副本。

这个模块只维护可重建的检索副本，真源仍然是 MySQL。它故意不引入
额外服务或第三方搜索依赖，用 SQLite 持久化文档元数据和倒排词频。
"""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from functools import lru_cache
from heapq import nlargest
from operator import add
import math
from pathlib import Path
import re
import sqlite3
from typing import Any

from app.core.config import get_settings
from app.integrations.hit_limits import limit_hits_by_type as _limit_hits_by_type
from app.memo.types import VectorDocument
from app.memo.types import VectorSearchHit


BM25_K1 = 1.5
BM25_B = 0.75


def tokenize(text: str) -> list[str]:
    """轻量 tokenizer：英文/数字按词，中文保留 unigram + bigram。"""
    tokens: list[str] = []
    normalized = (text or "").lower()
    for piece in re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]+", normalized):
        if re.fullmatch(r"[A-Za-z0-9_]+", piece):
            tokens.append(piece)
            continue
        # 正则只会给出非空字词；相邻字符拼接仍按原来的单字、双字顺序。
        tokens.extend(piece)
        tokens.extend(map(add, piece, piece[1:]))
    return tokens


def _scope(user_id, session_id, doc_types):
    """列表和删除必须使用完全相同的范围；这里只拼接占位符。"""
    where: list[str] = []
    params: list[Any] = []
    if user_id:
        where.append("user_id = ?")
        params.append(user_id)
    if session_id:
        where.append("session_id = ?")
        params.append(session_id)
    if doc_types:
        where.append(f"doc_type IN ({','.join('?' for _ in doc_types)})")
        params.extend(doc_types)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    return clause, params


def _remove(connection, ids):
    # 删除旧倒排再删除文档，覆盖写入和清理均使用调用方事务。
    keys = [(key,) for key in ids]
    connection.executemany("DELETE FROM terms WHERE doc_id = ?", keys)
    connection.executemany("DELETE FROM documents WHERE doc_id = ?", keys)


class KeywordIndex:
    """SQLite-backed BM25 index for memo keyword recall."""

    def __init__(self, path: str | Path | None = None) -> None:
        settings = get_settings()
        self.path = Path(path or settings.bm25_index_path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path))
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        self._ensure_schema(connection)
        return connection

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        # 原主键按词开头；覆盖/删除整篇文档需要反向索引。有效文档长度供精确统计使用。
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                doc_id TEXT PRIMARY KEY,
                doc_type TEXT NOT NULL,
                sql_id INTEGER NOT NULL,
                event_id TEXT,
                user_id TEXT NOT NULL,
                session_id TEXT,
                chunk_index INTEGER NOT NULL,
                role TEXT,
                content_hash TEXT NOT NULL,
                content TEXT NOT NULL,
                token_count INTEGER NOT NULL,
                created_at TEXT,
                embedding_model TEXT,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS terms (
                term TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                term_count INTEGER NOT NULL,
                PRIMARY KEY (term, doc_id),
                FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
            );
            -- 单词检索仍使用原词项索引，避免新旧库同分候选的读取顺序不同。
            CREATE INDEX IF NOT EXISTS ix_keyword_terms_term ON terms(term);
            CREATE INDEX IF NOT EXISTS ix_keyword_terms_doc ON terms(doc_id);
            CREATE INDEX IF NOT EXISTS ix_keyword_active_lengths ON documents(token_count) WHERE is_active = 1;
            CREATE INDEX IF NOT EXISTS ix_keyword_documents_scope ON documents(user_id, session_id, doc_type);
            """
        )

    def upsert_documents(self, documents: list[VectorDocument]) -> None:
        """写入或覆盖一批文档的 BM25 索引。"""
        if not documents:
            return
        with closing(self._connect()) as connection, connection:
            _remove(connection, (doc.doc_id for doc in documents))
            for document in documents:
                tokens = tokenize(document.content)
                counts = Counter(tokens)
                connection.execute(
                    """
                    INSERT INTO documents (
                        doc_id, doc_type, sql_id, event_id, user_id, session_id,
                        chunk_index, role, content_hash, content, token_count,
                        created_at, embedding_model, is_active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document.doc_id,
                        document.doc_type,
                        int(document.sql_id),
                        document.event_id,
                        document.user_id,
                        document.session_id,
                        int(document.chunk_index),
                        document.role,
                        document.content_hash,
                        document.content,
                        max(1, len(tokens)),
                        document.created_at,
                        document.embedding_model,
                        1 if document.is_active else 0,
                    ),
                )
                connection.executemany(
                    "INSERT INTO terms (term, doc_id, term_count) VALUES (?, ?, ?)",
                    [(term, document.doc_id, count) for term, count in counts.items()],
                )

    def delete_by_scope(
        self,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        doc_types: list[str] | None = None,
    ) -> dict[str, Any]:
        """删除指定范围的关键词索引副本。"""
        if not self.path.exists():
            return {"count": 0, "doc_ids": [], "truncated": False}
        clause, params = _scope(user_id, session_id, doc_types)
        with closing(self._connect()) as connection, connection:
            # 先取得写事务，防止选完 ID 后另一连接把同一 ID 改到其他会员名下。
            connection.execute("BEGIN IMMEDIATE")
            doc_ids = [row[0] for row in connection.execute(f"SELECT doc_id FROM documents {clause}", params)]
            _remove(connection, doc_ids)
        return {"count": len(doc_ids), "doc_ids": doc_ids[:100], "truncated": len(doc_ids) > 100}

    def list_documents(
        self,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        doc_types: list[str] | None = None,
        limit: int = 10000,
    ) -> list[dict[str, Any]]:
        """列出指定范围的 BM25 文档元数据，供 dry-run/诊断使用。"""
        if not self.path.exists():
            return []
        clause, params = _scope(user_id, session_id, doc_types)
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                f"SELECT doc_id, doc_type, sql_id, user_id, session_id FROM documents {clause} LIMIT ?",
                [*params, limit],
            ).fetchall()
        return [dict(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        user_id: str,
        session_id: str | None = None,
        limit_by_type: dict[str, int] | None = None,
        top_k: int = 50,
    ) -> list[VectorSearchHit]:
        """按 BM25 检索，返回与 recall 统一的 VectorSearchHit。"""
        if not self.path.exists():
            return []
        query_terms = tokenize(query)
        if not query_terms:
            return []
        term_counts = Counter(query_terms)
        types = [kind for kind, limit in (limit_by_type or {}).items() if limit > 0]
        if limit_by_type and not types:
            return []
        where = ["d.user_id = ?", "d.is_active = 1"]
        params = [*term_counts, user_id]
        if session_id:
            where.append("(d.session_id = ? OR d.session_id IS NULL)")
            params.append(session_id)
        if types:
            where.append(f"d.doc_type IN ({','.join('?' for _ in types)})")
            params.extend(types)

        with closing(self._connect()) as connection, connection:
            # 倒排、全局统计和回表共用同一读快照，不给每个命中词重复拷贝正文。
            connection.execute("BEGIN")
            matches = {}
            for key, length, term, count in connection.execute(
                f"""SELECT d.rowid, d.token_count, t.term, t.term_count
                    FROM terms t JOIN documents d ON d.doc_id = t.doc_id
                    WHERE t.term IN ({','.join('?' for _ in term_counts)}) AND {' AND '.join(where)}""", params
            ):
                if key not in matches:
                    matches[key] = (max(1, int(length)), {})
                matches[key][1][term] = count
            if not matches:
                return []
            total, average = connection.execute(
                "SELECT COUNT(*), AVG(token_count) FROM documents WHERE is_active = 1"
            ).fetchone()
            # 保留旧的全局文档频次口径（包括未启用的倒排项）和查询词的累加顺序。
            weights = {}
            for term, repetitions in term_counts.items():
                freq = connection.execute("SELECT COUNT(*) FROM terms WHERE term = ?", (term,)).fetchone()[0]
                freq = max(1, freq)
                weights[term] = repetitions * max(0.0, math.log(1 + (total - freq + 0.5) / (freq + 0.5)))

            scores = {}
            for key, (length, counts) in matches.items():
                norm = BM25_K1 * (1 - BM25_B + BM25_B * length / max(1.0, average))
                score = 0.0
                for term, weight in weights.items():
                    tf = counts.get(term, 0)
                    if tf > 0:
                        score += weight * (tf * (BM25_K1 + 1)) / max(tf + norm, 1e-9)
                if score > 0:
                    scores[key] = score
            # nlargest 保留同分候选的读取顺序；负数仍按历史切片语义处理。
            ranked = (nlargest(top_k, scores, key=scores.get) if top_k >= 0
                      else sorted(scores, key=scores.get, reverse=True)[:top_k])
            hits = []
            for start in range(0, len(ranked), 500):
                keys = ranked[start:start + 500]
                rows = connection.execute(
                    f"""SELECT rowid, doc_type, sql_id, event_id, user_id, session_id, chunk_index, role, content_hash
                        FROM documents WHERE rowid IN ({','.join('?' for _ in keys)})""", keys)
                by_key = {row["rowid"]: row for row in rows}
                for key in keys:
                    doc = by_key[key]
                    hits.append(VectorSearchHit(
                        doc_type=doc["doc_type"], sql_id=int(doc["sql_id"]), event_id=doc["event_id"] or None,
                        user_id=doc["user_id"], session_id=doc["session_id"] or None,
                        chunk_index=int(doc["chunk_index"] or 0), role=doc["role"] or None,
                        score=scores[key], content_hash=doc["content_hash"] or "",
                    ))
        return _limit_hits_by_type(hits, limit_by_type)

    def status(self) -> dict[str, Any]:
        """返回索引文件和文档数量，供运维状态页展示。"""
        if not self.path.exists():
            return {"path": str(self.path), "exists": False, "document_count": 0}
        with closing(self._connect()) as connection, connection:
            count = int(connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0] or 0)
        return {"path": str(self.path), "exists": True, "document_count": count}


@lru_cache(maxsize=1)
def get_keyword_index() -> KeywordIndex:
    """返回进程内共享的 BM25 索引封装。"""
    return KeywordIndex()


def upsert_documents(documents: list[VectorDocument]) -> None:
    get_keyword_index().upsert_documents(documents)


def delete_by_scope(
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    doc_types: list[str] | None = None,
) -> dict[str, Any]:
    return get_keyword_index().delete_by_scope(user_id=user_id, session_id=session_id, doc_types=doc_types)


def list_documents(
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    doc_types: list[str] | None = None,
    limit: int = 10000,
) -> list[dict[str, Any]]:
    return get_keyword_index().list_documents(user_id=user_id, session_id=session_id, doc_types=doc_types, limit=limit)


def search(
    query: str,
    *,
    user_id: str,
    session_id: str | None = None,
    limit_by_type: dict[str, int] | None = None,
    top_k: int = 50,
) -> list[VectorSearchHit]:
    return get_keyword_index().search(
        query,
        user_id=user_id,
        session_id=session_id,
        limit_by_type=limit_by_type,
        top_k=top_k,
    )
