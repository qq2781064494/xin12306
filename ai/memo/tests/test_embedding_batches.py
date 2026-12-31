"""通过本地传输替身验证编号、批处理和写入前的失败边界。"""

import json
import ssl
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.integrations.embedding import EmbeddingClientConfig
from app.memo import vector_index as index


def endpoint(monkeypatch, replies, *, size=1, url="http://127.0.0.1:8000/v1"):
    requests, clients = [], []
    create = httpx.AsyncClient
    config = EmbeddingClientConfig("test", "configured", url, "fixture", 5, batch_size=size)

    def respond(request):
        assert "cookie" not in request.headers
        requests.append(json.loads(request.content)["input"])
        body = replies.pop(0)
        if isinstance(body, bytes):
            return httpx.Response(200, content=body)
        return httpx.Response(200, json=body, headers={"Set-Cookie": "session=temporary; Path=/"})

    def client(**kwargs):
        clients.append(kwargs)
        return create(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(index, "get_embedding_client", lambda: config)
    return requests, clients


@pytest.mark.asyncio
async def test_response_indices_are_local_and_last_singleton_stays_a_string(monkeypatch):
    # 批内倒序、批间编号从零重新开始；最后一条兼容旧服务省略 index。
    batches = [{"model": "result", "data": [{"index": 1, "embedding": [i+1]}, {"index": 0, "embedding": [i]}]}
               for i in (1, 3)]
    batches.append({"model": "result", "data": [{"embedding": [5]}]})
    requests, clients = endpoint(monkeypatch, batches, size=2)
    vectors, model = await index.embed_texts(list("abcde"))
    assert (vectors, model) == ([[1], [2], [3], [4], [5]], "result")
    assert requests == [["a", "b"], ["c", "d"], "e"]
    assert len(clients) == 1
    context = clients[0]["verify"]
    assert clients[0]["trust_env"] is False and context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://127.0.0.1/v1", "https://example.invalid/v1", "http://localhost.example/v1"])
async def test_single_text_keeps_old_shape_and_nonlocal_transport_defaults(monkeypatch, url):
    requests, clients = endpoint(monkeypatch, [{"data": [{"embedding": [0.25]}]}], url=url)
    assert await index.embed_texts([]) == ([], "")
    assert not clients
    result = await index.embed_text("一条")
    assert (result.model, result.vector, requests) == ("configured", [0.25], ["一条"])
    assert clients[0]["trust_env"] is True and clients[0]["verify"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    b'{"data":[{"index":0,"embedding":[NaN]},{"index":1,"embedding":[2]}]}',
    b'{"data":[{"index":0,"embedding":[1e999]},{"index":1,"embedding":[2]}]}',
    {"data": []},
    {"data": [{"index": 0, "embedding": [1]}]},
    {"data": [{"index": 1, "embedding": [1]}, {"index": 1, "embedding": [2]}]},
    {"data": [{"index": -1, "embedding": [1]}, {"index": 0, "embedding": [2]}]},
    {"data": [{"index": False, "embedding": [1]}, {"index": 1, "embedding": [2]}]},
    {"data": [{"embedding": [1]}, {"embedding": [2]}]},
    {"data": [{"index": 0, "embedding": []}, {"index": 1, "embedding": [2]}]},
    {"data": [{"index": 0, "embedding": ["0.2"]}, {"index": 1, "embedding": [2]}]},
    {"data": [{"index": 0, "embedding": [True]}, {"index": 1, "embedding": [2]}]},
    {"data": [{"index": 0, "embedding": [1, 1]}, {"index": 1, "embedding": [2]}]},
    {"model": "unexpected", "data": [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [2]}]},
])
async def test_invalid_later_batch_cannot_publish_a_partial_index(monkeypatch, invalid):
    # 即使第一批成功，也必须在收到所有向量并确认一一对应后才能写索引。
    first = {"data": [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [2]}]}
    endpoint(monkeypatch, [first, invalid], size=2)
    vector, keyword = Mock(), Mock()
    monkeypatch.setattr(index, "get_milvus_index", vector)
    monkeypatch.setattr(index, "_upsert_keyword_documents", keyword)
    documents = [SimpleNamespace(content=str(n)) for n in range(4)]
    with pytest.raises(ValueError):
        await index.upsert_documents(documents)
    vector.assert_not_called()
    keyword.assert_not_called()


def test_persisted_chunks_keep_identity_and_empty_rows_suppress_resplitting():
    event = SimpleNamespace(id=81, user_id="owner", session_id="travel", event_id="event-81",
                            event_type="user_message", created_at=datetime(2031, 2, 3),
                            content_text="raw", summary_text="summary")
    saved = [SimpleNamespace(chunk_index=8, content="持久化内容", content_hash="stored")]
    for build, prefix, kind in [
        (index.build_vector_documents_for_event, "event_chunk", "conversation_chunk"),
        (index.build_vector_documents_for_event_summary, "event_summary", "conversation_summary"),
    ]:
        assert build(event, "model", chunk_rows=[]) == []
        [doc] = build(event, "model", chunk_rows=saved)
        assert (doc.doc_id, doc.doc_type, doc.content_hash) == (prefix + ":81:8", kind, "stored")
        assert (doc.content, doc.user_id, doc.session_id, doc.role) == ("持久化内容", "owner", "travel", "user")


def test_batch_setting_is_opt_in_and_bounded():
    from app.core.config import Settings

    minimal = dict(DATABASE_URL="local", ALEMBIC_DATABASE_URL="local", REDIS_URL="local")
    assert Settings(**minimal).EMBEDDING_BATCH_SIZE == 1
    for invalid in (0, -1, 129):
        with pytest.raises(ValueError, match="EMBEDDING_BATCH_SIZE"):
            Settings(**minimal, EMBEDDING_BATCH_SIZE=invalid)
