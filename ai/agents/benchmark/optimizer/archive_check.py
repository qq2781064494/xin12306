"""v20 独立语言首答的同答兼容性复核。禁止新模型请求、输入替换和线上写入。

分母始终为同一批 20 个 U 组历史样本。旧采集的分数不参与对照；
所有版本从当前相同的未改源码出发，包括已经支持零元的基线。
"""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator

from benchmark.rsi.__main__ import _run
from benchmark.rsi.proposal import validator
from benchmark.score import compare
from travel.common import digest
from travel.interpret import PROMPT, SCHEMA

from .candidates import MONEY_ACTIONS, propose


ROOT = Path(__file__).resolve().parents[2]
BANK = "tests/frozen_language_v20.json"
ANSWERS = "results/luna-v20-frozen-language-first.jsonl"
FILES = {
    BANK: "4c990dd0f1cc60bdd0f3cde17b55c4120a51dd767c6426154decc5a6014e3893",
    ANSWERS: "aee09cecbb962fd6fc1a376032b86316e1cc7f95f3bf4c60a6ed59b4005e1fb0",
}
WORKFLOW = "999f9ed89ce48fe46499fb4e0d1b85b20b3b76192d666d159fcad3113019eeb5"
CONTRACT = "65503de3d79ad5c879afe5fb49834bd3b987aaa86fa81b9f2723d1742be8c4a0"
SCHEMA_HASH = "084ab575060fe8f9172c544be32c0844805412a13a90efaeb25687ff19e6f53b"
IDS = [f"U{i:03}" for i in range(1, 21)]
SOURCES = ("travel/interpret.py", "travel/budget_evidence.py", "travel/advisor.py", "travel/common.py",
           "benchmark/score.py", "benchmark/rsi/__main__.py", "benchmark/rsi/proposal.py",
           "benchmark/optimizer/candidates.py", "benchmark/optimizer/archive_check.py")


def _sources():
    return {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES}


def _validate(bank, rows):
    # 仅准读取 v20 完整首答，末行 summary 是样本副本，不能再计一次。
    head, summary = rows[:-1], rows[-1]
    if (bank["version"] != "v20-frozen-language-independent-first" or bank["workflow_hash"] != WORKFLOW
            or summary["event"] != "summary" or summary["kind"] != "postfix_unseen_first"
            or summary["workflow_hash"] != WORKFLOW or summary["source_hash"] != digest(bank)
            or summary["model_calls"] != len(IDS) or summary["attempted"] != len(IDS)
            or [case["id"] for case in bank["cases"]] != IDS or [row["id"] for row in head] != IDS
            or len({digest(c["input"]) for c in bank["cases"]}) != len(IDS)
            or digest([PROMPT, SCHEMA]) != CONTRACT or digest(SCHEMA) != SCHEMA_HASH):
        raise ValueError("历史题目、版本、提示或采集记录不完整")
    checker = Draft202012Validator(SCHEMA)
    pairs = []
    for case, row, logged in zip(bank["cases"], head, summary["results"], strict=True):
        sample = row["sample"]
        if (row != {"event": "sample", **logged} or case["suite"] != "mandates"
                or row["skill"] != case["skill"] or sample["workflow_hash"] != WORKFLOW
                or sample["contract_hash"] != CONTRACT or sample["schema_hash"] != SCHEMA_HASH
                or sample["input_hash"] != digest(case["input"]) or "error" in sample
                or not checker.is_valid(sample["prediction"])):
            raise ValueError("历史首答与原题或结构契约不匹配")
        pairs.append((case, sample))
    return pairs


def _load():
    # 先校验原始文件的字节摘要，再解析同一份内存数据。不从目录里查找其他同名题集。
    data = {name: (ROOT / name).read_bytes() for name in FILES}
    if {name: sha256(raw).hexdigest() for name, raw in data.items()} != FILES:
        raise ValueError("冻结语言题集或首答已改变")
    return _validate(json.loads(data[BANK]), [json.loads(line) for line in data[ANSWERS].splitlines()])


def _manifest():
    provenance = dict(files=FILES.copy(), case_ids=IDS.copy(), workflow_hash=WORKFLOW,
                      contract_hash=CONTRACT, schema_hash=SCHEMA_HASH)
    sources = _sources()
    return dict(schema=1, mode="historical_same_response", archive_hash=digest(provenance),
                source_hash=digest(sources), sources=sources, **provenance)


def manifest():
    _load()
    return _manifest()


def _evaluate(case, sample, arms):
    # 只给程序原话和同一份结构化原答的独立副本。答案比较与出站摘要由宿主统一完成。
    row = dict(id=case["id"], input_hash=sample["input_hash"], expect_hash=digest(case["expect"]),
               prediction_hash=digest(sample["prediction"]), output_hashes={}, errors={})
    for name, check in arms.items():
        task = dict(text=case["input"]["text"], answer=deepcopy(sample["prediction"]))
        value = _run(check, task)
        if digest(task["answer"]) != row["prediction_hash"]:
            raise ValueError("程序改写了冻结首答")
        # 与原 U 组相同，程序拒绝不算答对；不输出原话、预测值、引文或私人字段。
        errors = compare("mandates", case["expect"], value)
        row[name] = not errors
        row["output_hashes"][name] = digest(value)
        row["errors"][name] = errors
    return row


def replay():
    metadata = _manifest()
    baseline = (ROOT / "travel/interpret.py").read_bytes()
    # 所有补丁独立生成后才加载题目；不向生成器泄漏失败项、题号或逐题评分。
    arms = {"baseline": validator(baseline)}
    hashes = {"baseline": sha256(baseline).hexdigest()}
    for action in MONEY_ACTIONS:
        source, _ = propose(baseline.decode("utf-8"), action)
        arms[action] = validator(source)
        hashes[action] = sha256(source.encode()).hexdigest()
    rows = [_evaluate(case, sample, arms) for case, sample in _load()]
    if metadata["sources"] != _sources():
        raise ValueError("评测期间源码发生变化")
    return dict(**metadata, rows=rows, hashes=hashes, calls=0, historical_predictions=len(rows))


if __name__ == "__main__":
    try:
        if sys.argv[1:] not in ([], ["--manifest"]):
            raise ValueError("不接受动态路径或其他参数")
        report = manifest() if sys.argv[1:] else replay()
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
    except (OSError, SyntaxError, KeyError, ValueError, TypeError, IndexError, RecursionError):
        sys.exit("ARCHIVE_CHECK_INVALID_INPUT_OR_EVIDENCE")
