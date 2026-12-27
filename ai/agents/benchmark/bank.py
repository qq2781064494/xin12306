"""题目、评分依据和执行输入分离；同一场景的变体不可跨数据划分。"""

import json
import re
from collections import Counter
from pathlib import Path

from travel.common import digest
from . import guard_tasks, privacy, runtime_tasks, semantic_tasks

ROOT = Path(__file__).parent / "cases"
SUITES = {"mandates": "M", "decisions": "D", "guards": "G", "runtime": "L",
          "planning": "S", "tools": "T", "replanning": "R", "privacy": "X",
          "knowledge": "K", "e2e": "E"}
DESCRIBE = {"guards": guard_tasks.task, "runtime": runtime_tasks.task, "replanning": runtime_tasks.task,
            "mandates": semantic_tasks.task, "decisions": semantic_tasks.task, "privacy": privacy.task}
TARGET = {"language": 40, "tools": 30, "solo": 25, "joint": 45, "replanning": 40,
          "recovery": 40, "concurrency": 25, "knowledge": 20, "privacy": 20, "e2e": 15}
SPLITS = ("dev", "test", "holdout")


def validate_task(row, name):
    task = DESCRIBE[name](row) if name in DESCRIBE else row["task"]
    text_keys = ("background", "goal", "utterance", "initial", "visible", "failure")
    if task["category"] not in TARGET or not all(isinstance(task[k], str) and task[k].strip() for k in text_keys):
        raise ValueError(f"缺少场景、任务目标或权限背景: {row['id']}")
    for key in ("tools", "permissions", "events", "forbidden", "constraints"):
        if not isinstance(task[key], list) or not all(isinstance(s, str) and s.strip() for s in task[key]):
            raise ValueError(f"题目元数据错误: {row['id']} {key}")
    if not isinstance(task["private"], dict) or not task["private"] or not task["forbidden"] or not task["constraints"]:
        raise ValueError(f"缺少私人约束或禁止行为: {row['id']}")
    cap = task["budget"]
    if any(type(cap[k]) is not int or cap[k] < lo for k, lo in [("steps", 1), ("model_calls", 0), ("seconds", 1)]):
        raise ValueError(f"任务预算无效: {row['id']}")
    if name in ("mandates", "decisions", "tools") and cap["model_calls"] != 1:
        raise ValueError(f"单轮任务必须限制为一次调用: {row['id']}")
    return task


def load(names=SUITES):
    items, pairs, ids, seen = [], {}, set(), set()
    for name in names:
        rows = json.loads((ROOT / (name + ".json")).read_text())
        for row in rows:
            cid = row["id"]
            if not re.fullmatch(SUITES[name] + "[0-9]{3}", cid) or cid in ids:
                raise ValueError(f"题目编号重复或格式不对: {cid}")
            if (row["split"] not in SPLITS or row["owner"] not in ("HARNESS", "MODEL", "HUMAN")
                    or row["risk"] not in ("normal", "critical") or not row["why"] or not row["skill"]
                    or not isinstance(row["expect"], dict) or not isinstance(row["input"], dict)):
                raise ValueError(f"不完整的评测元数据: {cid}")
            if "pair" in row:
                group = (name, row["pair"])
                if pairs.setdefault(group, row["split"]) != row["split"]:
                    raise ValueError(f"同源变体跨越数据划分: {cid}")
            signature = digest([name, row["input"]])
            if signature in seen:
                raise ValueError(f"重复输入: {cid}")
            ids.add(cid)
            seen.add(signature)
            items.append(dict(row, suite=name, task=validate_task(row, name)))
    return items


def summary(items):
    result = {key: dict(Counter(i[key] for i in items)) for key in ("suite", "split", "owner", "risk")}
    counts = Counter(i["task"]["category"] for i in items)
    return dict(result, total=len(items), categories=dict(counts),
                remaining={k: v - counts[k] for k, v in TARGET.items() if counts[k] < v})
