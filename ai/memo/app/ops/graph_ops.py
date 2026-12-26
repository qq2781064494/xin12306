"""Neo4j 图重建运维逻辑。

重建只读取 MySQL 真源，直接写入 Neo4j 投影，因此可以在丢失部分图数据、
首次启用 Neo4j 或升级图模型后重复执行。完整正文仍然留在 MySQL。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select

from app.db.models.event import MemoryEvent
from app.db.models.memory import Memory
from app.db.models.memory_conflict import MemoryConflict
from app.db.models.memory_event_link import MemoryEventLink
from app.db.models.persona import Persona
from app.db.models.scenario import Scenario
from app.db.models.scenario_version import ScenarioVersion
from app.db.session import AsyncSessionLocal
from app.integrations.neo4j import GraphOperationResult, get_neo4j_store


def _as_ids(value: Any) -> list[int]:
    """从 JSON 来源字段中抽取整数 ID，兼容旧数据的 dict/list 形态。"""
    if isinstance(value, dict):
        value = value.get("ids") or value.get("event_ids") or value.get("memory_ids") or value.get("scenario_ids") or []
    if not isinstance(value, list):
        return []
    return [int(item) for item in value if isinstance(item, int) or str(item).isdigit()]


def _node(label: str, key: str, user_id: str, **properties: Any) -> dict[str, Any]:
    """统一生成带用户隔离字段的图节点。"""
    return {"label": label, "key": key, "properties": {"user_id": user_id, **properties}}


def _edge(key: str, from_key: str, to_key: str, relation: str, user_id: str, **properties: Any) -> dict[str, Any]:
    """统一生成带稳定幂等键的图关系。"""
    return {"key": key, "from_key": from_key, "to_key": to_key, "relation": relation, "properties": {"user_id": user_id, **properties}}


async def rebuild_graph(*, user_id: str | None = None, replace: bool = False, execute: bool = False) -> dict[str, Any]:
    """按用户从 MySQL 重建图；默认只统计，不连接或修改 Neo4j。"""
    try:
        async with AsyncSessionLocal() as session:
            memory_query = select(Memory).order_by(Memory.id.asc())
            event_query = select(MemoryEvent).order_by(MemoryEvent.id.asc())
            link_query = select(MemoryEventLink).order_by(MemoryEventLink.id.asc())
            scenario_query = select(Scenario).order_by(Scenario.id.asc())
            version_query = select(ScenarioVersion).order_by(ScenarioVersion.id.asc())
            persona_query = select(Persona).order_by(Persona.id.asc())
            conflict_query = select(MemoryConflict).order_by(MemoryConflict.id.asc())
            if user_id is not None:
                memory_query = memory_query.where(Memory.user_id == user_id)
                event_query = event_query.where(MemoryEvent.user_id == user_id)
                link_query = link_query.where(MemoryEventLink.user_id == user_id)
                scenario_query = scenario_query.where(Scenario.user_id == user_id)
                version_query = version_query.where(ScenarioVersion.user_id == user_id)
                persona_query = persona_query.where(Persona.user_id == user_id)
                conflict_query = conflict_query.where(MemoryConflict.user_id == user_id)
            memories = list((await session.execute(memory_query)).scalars())
            events = list((await session.execute(event_query)).scalars())
            links = list((await session.execute(link_query)).scalars())
            scenarios = list((await session.execute(scenario_query)).scalars())
            versions = list((await session.execute(version_query)).scalars())
            personas = list((await session.execute(persona_query)).scalars())
            conflicts = list((await session.execute(conflict_query)).scalars())
    except Exception as exc:
        # 迁移尚未执行或 MySQL 暂时不可用时，CLI 返回下一步而不是打印密集堆栈。
        return {"operation": "graph_rebuild", "user_id": user_id, "execute": execute, "replace": replace, "ok": False, "error": str(exc), "next_action": "先执行 alembic upgrade head，再重新运行 graph-rebuild。"}

    users = sorted({row.user_id for row in memories + events + scenarios + personas + conflicts if row.user_id})
    if user_id and user_id not in users:
        users = [user_id]
    scenario_versions_by_id = {row.id: row for row in versions}
    versions_by_scenario: dict[int, list[Any]] = defaultdict(list)
    for version in versions:
        versions_by_scenario[version.scenario_id].append(version)
    event_by_id = {row.id: row for row in events}
    link_by_memory: dict[int, list[Any]] = defaultdict(list)
    for link in links:
        link_by_memory[link.memory_id].append(link)

    reports: list[dict[str, Any]] = []
    for scoped_user in users:
        scoped_memories = [row for row in memories if row.user_id == scoped_user]
        scoped_events = [row for row in events if row.user_id == scoped_user]
        scoped_scenarios = [row for row in scenarios if row.user_id == scoped_user]
        scoped_versions = [row for row in versions if row.user_id == scoped_user]
        scoped_personas = [row for row in personas if row.user_id == scoped_user]
        scoped_conflicts = [row for row in conflicts if row.user_id == scoped_user]
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        for event in scoped_events:
            nodes.append(_node("Event", f"event:{event.id}", scoped_user, mysql_id=event.id, event_id=event.event_id, content_hash=event.content_hash, preview=(event.summary_text or event.content_text or "")[:300]))
        for memory in scoped_memories:
            nodes.append(_node("L1Memory", f"memory:{memory.id}", scoped_user, memory_id=memory.id, memory_type=memory.memory_type, content_hash=memory.source_refs.get("content_hash") if isinstance(memory.source_refs, dict) else None, content_preview=memory.content[:300], claim_subject=memory.claim_subject, claim_predicate=memory.claim_predicate, claim_object=memory.claim_object, claim_polarity=memory.claim_polarity, claim_scope=memory.claim_scope, claim_confidence=memory.claim_confidence, status=memory.status))
            for link in link_by_memory.get(memory.id, []):
                if link.event_id in event_by_id:
                    edges.append(_edge(f"event:{link.event_id}:{link.relation_type}:{memory.id}", f"event:{link.event_id}", f"memory:{memory.id}", link.relation_type.upper(), scoped_user, inferred=bool(link.inferred)))
            if not link_by_memory.get(memory.id):
                # 旧 L1 没有显式 link 时，从 source_refs 做一次只读推断，供重建补全血缘。
                source_refs = memory.source_refs if isinstance(memory.source_refs, dict) else {}
                for event_id in _as_ids(source_refs.get("event_ids")):
                    if event_id in event_by_id:
                        edges.append(_edge(f"event:{event_id}:PRODUCES:{memory.id}", f"event:{event_id}", f"memory:{memory.id}", "PRODUCES", scoped_user, inferred=True))
        for scenario in scoped_scenarios:
            current_version = int(getattr(scenario, "current_version", 1) or 1)
            nodes.append(_node("L2Scenario", f"scenario:{scenario.id}", scoped_user, scenario_id=scenario.id, current_version=current_version, status=scenario.status))
            rows = versions_by_scenario.get(scenario.id) or []
            if not rows:
                rows = [None]  # 历史数据库没有版本表时，至少投影当前快照为 v1。
            for row in rows:
                version = int(row.version if row is not None else 1)
                title = row.title if row is not None else scenario.title
                summary = row.summary if row is not None else scenario.summary
                source_ids = _as_ids(row.source_memory_ids if row is not None else scenario.source_memory_ids)
                key = f"scenario:{scenario.id}:v{version}"
                nodes.append(_node("L2Version", key, scoped_user, scenario_id=scenario.id, version=version, title=title, summary_preview=summary[:300], current=version == current_version, status=(row.status if row is not None else scenario.status)))
                edges.append(_edge(f"scenario:{scenario.id}:has_version:{version}", f"scenario:{scenario.id}", key, "HAS_VERSION", scoped_user))
                for memory_id in source_ids:
                    if any(memory.id == memory_id for memory in scoped_memories):
                        edges.append(_edge(f"memory:{memory_id}:supports:{key}", f"memory:{memory_id}", key, "SUPPORTS", scoped_user))
        for persona in scoped_personas:
            pkey = f"persona:{scoped_user}"
            vkey = f"persona:{scoped_user}:v{persona.version}"
            nodes.append(_node("L3Persona", pkey, scoped_user, persona_id=persona.id, current_version=persona.version if persona.status == "active" else None))
            nodes.append(_node("L3Version", vkey, scoped_user, persona_id=persona.id, version=persona.version, content_preview=persona.content[:300], current=persona.status == "active", status=persona.status))
            edges.append(_edge(f"{pkey}:has_version:{persona.version}", pkey, vkey, "HAS_VERSION", scoped_user))
            if persona.version > 1:
                edges.append(_edge(f"persona:{scoped_user}:v{persona.version - 1}:superseded:{persona.version}", f"persona:{scoped_user}:v{persona.version - 1}", vkey, "SUPERSEDED_BY", scoped_user))
            for version_id in _as_ids(persona.source_scenario_version_ids):
                source_version = scenario_versions_by_id.get(version_id)
                if source_version is not None:
                    edges.append(_edge(f"scenario:{source_version.scenario_id}:v{source_version.version}:supports:{vkey}", f"scenario:{source_version.scenario_id}:v{source_version.version}", vkey, "SUPPORTS", scoped_user, inferred=False))
        for conflict in scoped_conflicts:
            relation = conflict.relation_type if conflict.relation_type in {"CONTRADICTS", "COEXISTS", "REFINES"} else "CONTRADICTS"
            edges.append(_edge(f"conflict:{conflict.id}", f"memory:{conflict.left_memory_id}", f"memory:{conflict.right_memory_id}", relation, scoped_user, status=conflict.status, winner_memory_id=conflict.winner_memory_id, loser_memory_id=conflict.loser_memory_id))
            if conflict.loser_memory_id and conflict.winner_memory_id:
                edges.append(_edge(f"memory:{conflict.loser_memory_id}:superseded:{conflict.winner_memory_id}", f"memory:{conflict.loser_memory_id}", f"memory:{conflict.winner_memory_id}", "SUPERSEDED_BY", scoped_user, conflict_id=conflict.id))
        report = {"user_id": scoped_user, "nodes": len(nodes), "edges": len(edges), "dry_run": not execute, "replaced": False}
        if execute:
            store = get_neo4j_store()
            if replace:
                deleted = await store.delete_user_subgraph(user_id=scoped_user)
                if not deleted.ok:
                    report["error"] = deleted.error
                    reports.append(report)
                    continue
                report["replaced"] = True
            written = await store.write_projection({"nodes": nodes, "edges": edges})
            report["ok"] = written.ok
            report["error"] = written.error
        reports.append(report)
    return {"operation": "graph_rebuild", "user_id": user_id, "execute": execute, "replace": replace, "users": reports, "total_nodes": sum(item["nodes"] for item in reports), "total_edges": sum(item["edges"] for item in reports)}
