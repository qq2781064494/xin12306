"""默认关键词检索的层级预算、授权范围和摘要补查回归。"""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.models.event import MemoryEvent
from app.db.models.memory import Memory
from app.db.models.persona import Persona
from app.db.models.scenario import Scenario
from app.memo import recall


@pytest.fixture
def keyword_store(monkeypatch):
    engine = create_engine("sqlite://")
    for model in (Persona, Scenario, Memory, MemoryEvent):
        model.__table__.create(engine)
    monkeypatch.setattr(recall, "get_settings", lambda: SimpleNamespace(recall_keyword_backend="like_bm25"))
    with Session(engine) as db:
        calls = []

        async def execute(statement, params):
            calls.append(statement)
            return db.execute(statement, params)

        async def query(*, user="alice", session="s", text="rail", **limits):
            calls.clear()
            return await recall.search_keyword_hits(SimpleNamespace(execute=execute), user_id=user,
                                                    session_id=session, query=text, limit_by_type=limits)

        yield db, query, calls
    engine.dispose()


def event(n, summary, *, user="alice", session="s", text="rail"):
    return MemoryEvent(id=n, event_id=f"e{n}", user_id=user, session_id=session,
                       event_type="user_message", source="test", content_text=text,
                       summary_text=summary, content_json={"large": "metadata" * 1000})


@pytest.mark.asyncio
async def test_complete_prefix_and_empty_match_need_only_one_event_read(keyword_store):
    db, query, calls = keyword_store
    db.add_all([event(i, "rail") for i in range(1, 7)])
    db.commit()
    limits = dict(conversation_summary=1, conversation_chunk=1)
    hits = await query(**limits)
    assert len(calls) == 1
    assert [hit.content_hash for hit in hits] == [
        "keyword:summary:6", "keyword:summary:5", "keyword:summary:4",
        "keyword:chunk:6", "keyword:chunk:5", "keyword:chunk:4", "keyword:chunk:3"]
    assert all(hit.role == "user" for hit in hits)
    assert not await query(text="unmatched", **limits)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_sparse_summaries_do_not_displace_current_raw_hits(keyword_store):
    db, query, calls = keyword_store
    # 最新四条没有摘要，旧摘要必须补查。仅摘要含词的事件仍需进入摘要候选。
    db.add_all([event(i, "rail" if i < 4 else None, text="other" if i == 1 else "rail")
                for i in range(1, 8)])
    db.commit()
    combined = await query(conversation_summary=1, conversation_chunk=1)
    assert len(calls) == 2
    summaries = await query(conversation_summary=1)
    raw = await query(conversation_chunk=1)
    assert [h.sql_id for h in summaries] == [3, 2, 1]
    assert [h.sql_id for h in raw] == [7, 6, 5, 4]
    assert combined == summaries + raw


@pytest.mark.asyncio
async def test_cached_query_shape_rebinds_owner_session_terms_and_limits(keyword_store):
    db, query, calls = keyword_store
    db.add_all([event(1, "rail"), event(2, "rail", user="bob"),
                event(3, "road", session="t", text="road")])
    db.add_all([Memory(id=i, user_id="alice", session_id="t", memory_type="fact",
                       content="rail", priority=i) for i in range(1, 10)])
    db.add_all([Scenario(id=1, user_id="alice", title="rail", summary="text", heat=4),
                Persona(id=1, user_id="alice", content="rail", status="inactive"),
                Persona(id=2, user_id="alice", content="rail", status="active")])
    db.commit()
    hits = await query(persona=1, scenario=1, memory=1, conversation_chunk=1)
    assert [h.sql_id for h in hits] == [2, 1, 9, 8, 7, 6, 1]
    assert [h.sql_id for h in await query(user="bob", memory=2, conversation_chunk=2)] == [2]
    assert [h.sql_id for h in await query(session="t", text="road", conversation_chunk=2)] == [3]
    assert len(await query(memory=2)) == 8
    assert not await query(memory=0, conversation_summary=0, conversation_chunk=0)
    assert not calls
