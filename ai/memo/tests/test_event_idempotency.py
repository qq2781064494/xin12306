"""L0 memory_events 幂等写入测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.memo import storage as storage_module
from app.memo.storage import create_memory_event


class FakeWriteSession:
    """只覆盖 create_memory_event 需要的最小写入 session。"""

    def __init__(self) -> None:
        self.added = []
        self.flushed = False
        self.rolled_back = False

    def add(self, item):
        self.added.append(item)

    async def execute(self, query):
        # 新事件在同一事务里查询图投影队列；两个独立写入会话都没有历史记录。
        assert query.column_descriptions[0]["entity"] is storage_module.GraphOutbox
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    async def flush(self):
        self.flushed = True
        for index, item in enumerate(self.added, start=1):
            if getattr(item, "id", None) is None:
                item.id = index

    async def refresh(self, item):
        if getattr(item, "id", None) is None:
            item.id = len(self.added)

    async def rollback(self):
        self.rolled_back = True


async def _capture(session: FakeWriteSession, **overrides):
    payload = {
        "event_id": "evt-1",
        "user_id": "u1",
        "session_id": "s1",
        "event_type": "user_message",
        "source": "user",
        "actor": "user",
        "status": "done",
        "content_text": "hello",
    }
    payload.update(overrides)
    return await create_memory_event(session, **payload)


@pytest.mark.asyncio
async def test_create_memory_event_reuses_existing_event_id(monkeypatch):
    existing = SimpleNamespace(id=7, event_id="evt-same", content_text="hello")
    monkeypatch.setattr(storage_module, "get_memory_event_by_event_id", lambda *args, **kwargs: _async(existing))

    session = FakeWriteSession()
    event = await _capture(session, event_id="evt-same", content_text="changed")

    assert event is existing
    assert session.added == []
    assert session.flushed is False


@pytest.mark.asyncio
async def test_create_memory_event_reuses_external_request_id(monkeypatch):
    existing = SimpleNamespace(id=8, event_id="evt-req-1")
    monkeypatch.setattr(storage_module, "get_memory_event_by_event_id", lambda *args, **kwargs: _async(None))
    monkeypatch.setattr(storage_module, "find_memory_event_by_request_id", lambda *args, **kwargs: _async(existing))

    session = FakeWriteSession()
    event = await _capture(session, event_id="evt-req-2", request_id="req-1")

    assert event is existing
    assert session.added == []
    assert session.flushed is False


@pytest.mark.asyncio
async def test_create_memory_event_reuses_turn_dedupe_scope(monkeypatch):
    existing = SimpleNamespace(id=9, event_id="evt-dedupe-1")
    monkeypatch.setattr(storage_module, "get_memory_event_by_event_id", lambda *args, **kwargs: _async(None))
    monkeypatch.setattr(storage_module, "find_memory_event_by_request_id", lambda *args, **kwargs: _async(None))
    monkeypatch.setattr(storage_module, "find_memory_event_by_dedupe_key", lambda *args, **kwargs: _async(existing))

    session = FakeWriteSession()
    event = await _capture(
        session,
        event_id="evt-dedupe-2",
        turn_id="turn-1",
        dedupe_key="user_input:turn-1",
    )

    assert event is existing
    assert session.added == []
    assert session.flushed is False


@pytest.mark.asyncio
async def test_same_content_hash_with_different_keys_is_not_auto_deduped(monkeypatch):
    monkeypatch.setattr(storage_module, "get_memory_event_by_event_id", lambda *args, **kwargs: _async(None))
    monkeypatch.setattr(storage_module, "find_memory_event_by_request_id", lambda *args, **kwargs: _async(None))
    monkeypatch.setattr(storage_module, "find_memory_event_by_dedupe_key", lambda *args, **kwargs: _async(None))

    first_session = FakeWriteSession()
    second_session = FakeWriteSession()
    first = await _capture(first_session, event_id="evt-hash-1", request_id="req-1", content_text="same")
    second = await _capture(second_session, event_id="evt-hash-2", request_id="req-2", content_text="same")

    assert first.event_id == "evt-hash-1"
    assert second.event_id == "evt-hash-2"
    assert first.content_hash == second.content_hash


async def _async(value):
    return value
