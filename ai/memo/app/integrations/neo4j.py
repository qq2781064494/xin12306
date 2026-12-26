"""Neo4j 图投影与查询封装。

MySQL 是业务真源，Neo4j 只接收可重放的投影事件。这里集中处理 Driver
生命周期、Cypher 白名单、超时降级和用户范围过滤，避免业务模块各自拼接图查询。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock
from typing import Any

from app.core.config import get_settings

try:  # 允许没有安装 Neo4j 依赖的旧环境继续导入主链模块。
    from neo4j import GraphDatabase, RoutingControl
except ImportError:  # pragma: no cover - 由部署依赖安装保证生产环境可用
    GraphDatabase = None  # type: ignore[assignment,misc]
    RoutingControl = None  # type: ignore[assignment,misc]


NODE_LABELS = {
    "Event": "Event",
    "L1Memory": "L1Memory",
    "L2Scenario": "L2Scenario",
    "L2Version": "L2Version",
    "L3Persona": "L3Persona",
    "L3Version": "L3Version",
}
RELATION_TYPES = {
    "PRODUCES",
    "REINFORCES",
    "SUPPORTS",
    "HAS_VERSION",
    "SUPERSEDED_BY",
    "MERGED_INTO",
    "RESTORED_AS",
    "CONTRADICTS",
    "COEXISTS",
    "REFINES",
}


@dataclass(slots=True)
class GraphOperationResult:
    """图操作的稳定返回结构，供 outbox、召回和 CLI 共用。"""

    ok: bool
    data: dict[str, Any]
    error: str | None = None


class Neo4jGraphStore:
    """按进程懒加载同步 Driver，并为异步业务提供线程封装。"""

    def __init__(self) -> None:
        self._driver: Any | None = None
        self._lock = Lock()

    @property
    def settings(self):
        return get_settings()

    @property
    def enabled(self) -> bool:
        return bool(self.settings.NEO4J_ENABLED and self.settings.NEO4J_PASSWORD)

    def _get_driver(self) -> Any:
        if not self.enabled:
            raise RuntimeError("Neo4j is disabled or NEO4J_PASSWORD is not configured")
        if GraphDatabase is None:
            raise RuntimeError("neo4j Python driver is not installed")
        with self._lock:
            if self._driver is None:
                # Driver 延迟到第一次真实调用后创建，避免导入普通 CLI 时连接外部服务。
                self._driver = GraphDatabase.driver(
                    self.settings.NEO4J_URI,
                    auth=(self.settings.NEO4J_USER, self.settings.NEO4J_PASSWORD),
                )
            return self._driver

    def _execute(self, query: str, parameters: dict[str, Any] | None = None, *, write: bool = False) -> list[dict[str, Any]]:
        driver = self._get_driver()
        records, _, _ = driver.execute_query(
            query,
            parameters or {},
            database_=self.settings.NEO4J_DATABASE,
            routing_=RoutingControl.WRITE if write else RoutingControl.READ,
        )
        return [record.data() for record in records]

    async def verify_connectivity(self) -> GraphOperationResult:
        """检查连接状态；失败时只返回结构化错误，不抛到业务主链。"""
        try:
            result = await asyncio.wait_for(asyncio.to_thread(self._execute, "RETURN 1 AS ok"), timeout=self.settings.GRAPH_RECALL_TIMEOUT_SECONDS)
            return GraphOperationResult(True, {"connected": True, "result": result})
        except Exception as exc:
            return GraphOperationResult(False, {"connected": False}, error=str(exc))

    async def init_schema(self) -> GraphOperationResult:
        """创建基础唯一约束和查询索引。"""
        queries = [
            "CREATE CONSTRAINT memo_node_key IF NOT EXISTS FOR (n:MemoNode) REQUIRE n.key IS UNIQUE",
            "CREATE INDEX memo_node_user_id IF NOT EXISTS FOR (n:MemoNode) ON (n.user_id)",
            "CREATE INDEX memo_l1_claim_lookup IF NOT EXISTS FOR (n:L1Memory) ON (n.user_id, n.claim_predicate, n.claim_scope)",
        ]
        try:
            for query in queries:
                await asyncio.wait_for(asyncio.to_thread(self._execute, query, None, write=True), timeout=5.0)
            return GraphOperationResult(True, {"initialized": True, "query_count": len(queries)})
        except Exception as exc:
            return GraphOperationResult(False, {"initialized": False}, error=str(exc))

    def _write_projection_sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        """在一个 Neo4j 事务中幂等写入节点和关系。"""
        driver = self._get_driver()
        nodes = payload.get("nodes") or []
        edges = payload.get("edges") or []
        with driver.session(database=self.settings.NEO4J_DATABASE) as session:
            with session.begin_transaction() as tx:
                for node in nodes:
                    label = NODE_LABELS.get(str(node.get("label")))
                    if not label:
                        raise ValueError(f"Unsupported graph node label: {node.get('label')}")
                    props = dict(node.get("properties") or {})
                    props["key"] = str(node["key"])
                    tx.run(
                        f"MERGE (n:MemoNode:{label} {{key: $key}}) SET n += $properties",
                        key=props["key"],
                        properties=props,
                    ).consume()
                for edge in edges:
                    relation = str(edge.get("relation"))
                    if relation not in RELATION_TYPES:
                        raise ValueError(f"Unsupported graph relation: {relation}")
                    props = dict(edge.get("properties") or {})
                    props["key"] = str(edge["key"])
                    tx.run(
                        f"MATCH (a:MemoNode {{key: $from_key}}), (b:MemoNode {{key: $to_key}}) "
                        f"MERGE (a)-[r:{relation} {{key: $edge_key}}]->(b) SET r += $properties",
                        from_key=str(edge["from_key"]),
                        to_key=str(edge["to_key"]),
                        edge_key=props["key"],
                        properties=props,
                    ).consume()
        return {"nodes": len(nodes), "edges": len(edges)}

    async def write_projection(self, payload: dict[str, Any]) -> GraphOperationResult:
        try:
            data = await asyncio.to_thread(self._write_projection_sync, payload)
            return GraphOperationResult(True, data)
        except Exception as exc:
            return GraphOperationResult(False, {}, error=str(exc))

    async def expand_recall(self, *, user_id: str, memory_ids: list[int], route: str) -> GraphOperationResult:
        """从 L1 种子向当前稳定层、原始事件和冲突邻居有限扩展。"""
        if not self.enabled or not memory_ids:
            return GraphOperationResult(True, {"memories": [], "scenarios": [], "personas": [], "events": [], "conflicts": [], "paths": []})
        query = """
        UNWIND $memory_ids AS memory_id
        MATCH (m:MemoNode:L1Memory {user_id: $user_id, memory_id: memory_id})
        OPTIONAL MATCH (e:MemoNode:Event {user_id: $user_id})-[:PRODUCES|REINFORCES]->(m)
        OPTIONAL MATCH (m)-[:SUPPORTS]->(s:MemoNode:L2Version {user_id: $user_id, current: true})
        OPTIONAL MATCH (s)-[:SUPPORTS]->(p:MemoNode:L3Version {user_id: $user_id, current: true})
        OPTIONAL MATCH (m)-[c:CONTRADICTS]-(other:MemoNode:L1Memory {user_id: $user_id})
        WHERE c IS NULL OR c.status = 'resolved'
        RETURN m.memory_id AS memory_id,
               collect(DISTINCT s.scenario_id) AS scenario_ids,
               collect(DISTINCT p.persona_id) AS persona_ids,
               collect(DISTINCT e.mysql_id) AS event_ids,
               collect(DISTINCT other.memory_id) AS conflict_ids
        """
        try:
            rows = await asyncio.wait_for(
                asyncio.to_thread(self._execute, query, {"user_id": user_id, "memory_ids": memory_ids}),
                timeout=self.settings.GRAPH_RECALL_TIMEOUT_SECONDS,
            )
            result = {"memories": memory_ids, "scenarios": [], "personas": [], "events": [], "conflicts": [], "paths": rows, "route": route}
            for row in rows:
                result["scenarios"].extend(int(item) for item in row.get("scenario_ids", []) if item is not None)
                result["personas"].extend(int(item) for item in row.get("persona_ids", []) if item is not None)
                result["events"].extend(int(item) for item in row.get("event_ids", []) if item is not None)
                result["conflicts"].extend(int(item) for item in row.get("conflict_ids", []) if item is not None)
            for key in ("scenarios", "personas", "events", "conflicts"):
                result[key] = list(dict.fromkeys(result[key]))
            return GraphOperationResult(True, result)
        except Exception as exc:
            return GraphOperationResult(False, {}, error=str(exc))

    async def lineage(self, *, user_id: str, key: str, depth: int = 3) -> GraphOperationResult:
        query = """
        MATCH (root:MemoNode {user_id: $user_id, key: $key})
        CALL {
            WITH root
            MATCH path=(ancestor:MemoNode {user_id: $user_id})-[*1..3]->(root)
            RETURN path
            UNION
            WITH root
            RETURN null AS path
        }
        RETURN root.key AS root_key, collect(path) AS paths
        """
        try:
            rows = await asyncio.to_thread(self._execute, query, {"user_id": user_id, "key": key})
            return GraphOperationResult(True, {"key": key, "depth": min(max(depth, 1), 3), "paths": rows})
        except Exception as exc:
            return GraphOperationResult(False, {}, error=str(exc))

    async def delete_user_subgraph(self, *, user_id: str) -> GraphOperationResult:
        query = "MATCH (n:MemoNode {user_id: $user_id}) DETACH DELETE n"
        try:
            await asyncio.to_thread(self._execute, query, {"user_id": user_id}, write=True)
            return GraphOperationResult(True, {"deleted": True, "user_id": user_id})
        except Exception as exc:
            return GraphOperationResult(False, {}, error=str(exc))

    async def close(self) -> None:
        """关闭进程级 Driver；测试和宿主 shutdown 会调用。"""
        with self._lock:
            driver, self._driver = self._driver, None
        if driver is not None:
            await asyncio.to_thread(driver.close)


@lru_cache(maxsize=1)
def get_neo4j_store() -> Neo4jGraphStore:
    """返回进程内唯一图存储实例。"""
    return Neo4jGraphStore()
