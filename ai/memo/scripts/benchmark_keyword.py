"""本机 SQLite BM25 复测。临时库只含合成文档，计时后校验读写、排序和权限范围。"""

import argparse
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
from time import perf_counter


def document(i, kind):
    from app.memo.types import VectorDocument

    # 同一批存在跨会员同名会话和无会话的稳定层；定长正文模拟常见重复词与少数标识符。
    topic = "乘车改签 证件核验" if i % 3 else "站点查询 车次时间"
    text = f"route{i} station{i % 80} {topic} 行李托运 北京南 上海虹桥 ".ljust(500, "行")
    return VectorDocument(f"doc:{i}", kind, i, None, f"user{i % 4}",
                          None if kind == "persona" else f"s{i % 8}", text, 0, None,
                          "2031-01-01 00:00:00", hashlib.sha256(text.encode()).hexdigest(),
                          "fixture", is_active=(i % 13 != 0))


def timed(fn):
    start = perf_counter()
    result = fn()
    return (perf_counter() - start) * 1000, result


def run(folder, count, repeat):
    from app.integrations.keyword_index import KeywordIndex

    idx = KeywordIndex(folder / f"{count}.sqlite")
    docs = [document(i, ("persona", "memory", "scenario", "conversation_chunk", "conversation_summary")[i % 5])
            for i in range(count)]
    result = {}
    result["build_ms"], _ = timed(lambda: idx.upsert_documents(docs))
    assert idx.status()["document_count"] == count
    with sqlite3.connect(idx.path) as db:
        result["pages"] = db.execute("PRAGMA page_count").fetchone()[0]
        result["page_size"] = db.execute("PRAGMA page_size").fetchone()[0]
        result["postings"] = db.execute("SELECT COUNT(*) FROM terms").fetchone()[0]
        result["delete_plan"] = db.execute("EXPLAIN QUERY PLAN DELETE FROM terms WHERE doc_id=?", ("doc:8",)).fetchone()[-1]

    for name, query in [("sparse", "route8"), ("broad", "乘车改签 证件核验"),
                        ("empty", "unseen_identifier"), ("zero", "行李托运")]:
        calls, expected = [], None
        for _ in range(repeat + 1):
            elapsed, hits = timed(lambda: idx.search(query, user_id="user0", session_id="s0", top_k=50))
            calls.append(elapsed)
            assert all(h.user_id == "user0" and h.session_id in ("s0", None) for h in hits)
            assert bool(hits) == (name in {"sparse", "broad"}), name
            if expected is None:
                expected = hits
            assert expected == hits
        result[name] = dict(times=calls[1:], hits=[asdict(h) for h in expected])

    # 重写同一批主键，随后按私有会话删除；重建待删集的耗时不计入删除。
    batch = [replace(doc, user_id="writer", session_id="target") for doc in docs[:min(64, count // 2)]]
    result["batch"] = len(batch)
    writes, deletes = [], []
    for _ in range(repeat + 1):
        idx.upsert_documents(batch)
        elapsed, _ = timed(lambda: idx.upsert_documents(batch))
        writes.append(elapsed)
        elapsed, removed = timed(lambda: idx.delete_by_scope(user_id="writer", session_id="target"))
        deletes.append(elapsed)
        assert sorted(removed["doc_ids"]) == sorted(doc.doc_id for doc in batch)
        assert idx.status()["document_count"] == count - len(batch)
    result["overwrite_ms"], result["delete_ms"] = writes[1:], deletes[1:]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--sizes", type=int, nargs="+", default=[32, 8192], help="各临时库的独立文档数量")
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.source.resolve()))
    os.environ["XIN_CONFIG_FILE"] = str(args.source.resolve().parents[1] / "config/fixtures/memo.yaml")
    if args.output.exists():
        parser.error("请使用新输出路径")
    if args.repeat < 1 or min(args.sizes) < 32 or len(set(args.sizes)) != len(args.sizes):
        parser.error("每组至少 32 份文档，规模不能重复，至少测量一次")
    previous = json.loads(args.compare.read_text()) if args.compare else None
    with tempfile.TemporaryDirectory() as temp:
        results = {}
        for size in args.sizes:
            group = results[str(size)] = run(Path(temp), size, args.repeat)
            if previous:
                for case in ("sparse", "broad", "empty", "zero"):
                    assert group[case]["hits"] == previous[str(size)][case]["hits"], (size, case)
            print(size, group["delete_plan"], statistics.median(group["overwrite_ms"]), flush=True)
        with args.output.open("x") as output:
            json.dump(results, output)
