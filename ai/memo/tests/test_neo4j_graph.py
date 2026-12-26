"""Neo4j 图投影的无外部服务单元测试。"""

from app.ops.graph_ops import _as_ids, _edge, _node


def test_graph_payload_has_stable_keys_and_user_scope():
    """节点和关系必须带稳定 key 与 user_id，才能满足 MERGE 和用户隔离。"""
    node = _node("L1Memory", "memory:7", "user-a", memory_id=7, status="active")
    edge = _edge("event:3:produces:7", "event:3", "memory:7", "PRODUCES", "user-a")
    assert node["key"] == "memory:7"
    assert node["properties"]["user_id"] == "user-a"
    assert edge["relation"] == "PRODUCES"
    assert edge["properties"]["user_id"] == "user-a"


def test_as_ids_accepts_legacy_json_shapes():
    """历史 source_refs 的 list/dict 两种形态都能用于重建血缘。"""
    assert _as_ids([1, "2", "bad"]) == [1, 2]
    assert _as_ids({"event_ids": [3, "4"]}) == [3, 4]
    assert _as_ids({"ids": [3, "4"]}) == [3, 4]
