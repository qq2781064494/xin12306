"""独立盲测动作表。完整模式读取一个固定 JSON 请求，--manifest 与 --offline 永不调用模型。

选择器只对锁定后的动作表计分；这里没有候选策略优先级，也不接收优化器身份或动态题目。
"""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
import time

from benchmark.audit import cli_version
from benchmark.rsi import prompt_trial as trial
from benchmark.rsi.__main__ import evaluate as evaluate_money
from benchmark.rsi.proposal import validator
from travel.budget import metered
from travel.common import digest, iso
from travel.interpret import PROMPT, SCHEMA
from travel.prompt_fragments import FRAGMENTS
from travel.prompt_runtime import BASE_HASH, combine_prompt
from travel.providers import EVAL_EFFORT, EVAL_MODEL

from .candidates import MONEY_ACTIONS, propose
from .holdout import FINGERPRINT, VERSION, frozen


REQUEST = {"schema": 1, "experiment": "policy_v1", "suite_hash": FINGERPRINT}
ROOT = Path(__file__).resolve().parents[2]
# 只锁定运行、生成及评分所依赖的源码，测试文件和实验报告不能改变同一批行为。
FILES = (
    "travel/interpret.py", "travel/advisor.py", "travel/budget.py", "travel/budget_evidence.py",
    "travel/providers.py", "travel/common.py", "travel/prompt_runtime.py", "travel/prompt_fragments.py",
    "benchmark/audit.py", "benchmark/score.py", "benchmark/rsi/__main__.py", "benchmark/rsi/proposal.py",
    "benchmark/rsi/prompt_trial.py", "benchmark/optimizer/holdout.py", "benchmark/optimizer/candidates.py",
    "benchmark/optimizer/evaluate.py",
)


def sources():
    return {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in FILES}


def index_row(group, case):
    return dict(id=case["id"], family=case["family"], group=group, split=case["split"])


def manifest():
    # 选择器可先锁定配额和任务族，只公开配对所需的元数据，不提供题面、标签、原答和答案。
    return dict(suite_hash=FINGERPRINT, rows=[index_row(group, case)
                for group, items in frozen().items() for case in items])


def monetary_actions(groups):
    """三个程序候选只取同一份基线；两个金额组全部同答对照，不挑出有利于本候选的题。"""
    baseline = (ROOT / "travel/interpret.py").read_text("utf-8")
    base = validator(baseline)
    actions = {}
    for action in MONEY_ACTIONS:
        start = time.monotonic()
        source, patch = propose(baseline, action)
        candidate = validator(source)
        rows = []
        for group in ("fen", "yuan"):
            for item in groups[group]:
                score = evaluate_money(item, base, candidate)
                rows.append(dict(score, family=item["family"], group=group, source=item["source"],
                                 input_hash=digest(item["input"]), expect_hash=digest(item["expect"]),
                                 answer_hash=digest(item["answer"])))
        actions[action] = dict(base_hash=trial.sha(baseline), candidate_hash=trial.sha(source), patch=patch,
                               rows=rows, calls=0, elapsed_ms=round((time.monotonic() - start) * 1000))
    return actions


def _check_receipt(receipt, prompt, payload, schema):
    # 答案与用量需要各自的可核对回执；缺失或重复计费不补默认成功。
    if receipt.get("error"):
        return receipt["error"]
    if (receipt.get("input_hash") != digest(payload) or receipt.get("prompt_hash") != trial.sha(prompt)
            or receipt.get("schema_hash") != digest(schema) or not receipt.get("response_hash")):
        return "RECEIPT_MISMATCH"
    if any(type(receipt.get(k)) is not int or receipt[k] < 0 for k in ("input_tokens", "output_tokens")):
        return "MISSING_USAGE"
    return None


async def prompt_action(cases):
    # 输入给生成器的唯一内容是现有提示与 P2 已批准语义维度，禁止传题目、原话、参考答案。
    payload = {"base_prompt": PROMPT}
    generator = await trial.call(trial.GUIDE, payload, trial.GENERATOR)
    action = dict(base_hash=BASE_HASH, extra=None, candidate_hash=None, generator=generator, rows=[])
    problem = _check_receipt(generator, trial.GUIDE, payload, trial.GENERATOR)
    if problem:
        return action, [problem, "NOT_RUN"]
    try:
        extra = "".join(generator["prediction"][k] for k in FRAGMENTS)
        candidate = combine_prompt(extra)
    except (KeyError, ValueError, TypeError):
        return action, ["INVALID_GENERATION", "NOT_RUN"]
    action.update(extra=extra, candidate_hash=trial.sha(candidate))

    # 沿用 P2 的并发上限、交替顺序、单次调用和失败停派策略。每条首答同时独立评分原答与校验后结果。
    pairs, errors = await trial.collect(cases, candidate)
    for case, row in zip(cases, pairs, strict=True):
        if row["id"] != case["id"] or row["input_hash"] != digest(case["input"]):
            errors.append("PAIR_MISMATCH")
        for prefix, prompt in (("baseline", PROMPT), ("candidate", candidate)):
            problem = _check_receipt(row[prefix + "_receipt"], prompt, case["input"], SCHEMA)
            if problem:
                errors.append(problem)
        action["rows"].append(dict(row, family=case["family"], group="prompt", source=case["source"]))
    return action, errors


async def run(request, *, offline=False):
    if not isinstance(request, dict) or type(request.get("schema")) is not int or request != REQUEST:
        raise ValueError("只接受已冻结的动作表请求")
    started = time.monotonic()
    at = iso(time.time())
    files = sources()
    groups = frozen()
    actions = monetary_actions(groups)
    errors = []
    version = None
    if not offline:
        try:
            version = await cli_version()
        except (OSError, TimeoutError, SystemExit):
            errors.append("CLI_UNAVAILABLE")

    with metered(**trial.LIMITS) as budget:
        if version:
            action, issues = await prompt_action(groups["prompt"])
            errors.extend(issues)
            actions["pretrip_access"] = action
        usage = budget.snapshot()
    if "pretrip_access" in actions:
        action.update(calls=usage["model_calls"], elapsed_ms=usage["elapsed_ms"])
        receipts = [action["generator"], *(row[k] for row in action["rows"]
                                            for k in ("baseline_receipt", "candidate_receipt"))]
        for key in ("input_tokens", "output_tokens"):
            if sum(r.get(key) or 0 for r in receipts) != usage[key]:
                errors.append("USAGE_MISMATCH")
    if usage["model_calls"] != (0 if offline else trial.LIMITS["model_limit"]) or usage["rejected"]:
        errors.append("INCOMPLETE")
    if (usage["mcp_calls"] or usage["elapsed_ms"] > 1000 * trial.LIMITS["seconds"] or
            usage["input_tokens"] + usage["output_tokens"] > trial.LIMITS["token_limit"]):
        errors.append("BUDGET_EXCEEDED")
    if files != sources():
        errors.append("SOURCE_CHANGED")

    return dict(**REQUEST, version=VERSION, mode="offline" if offline else "full", at=at,
                provider="codex", model=EVAL_MODEL, effort=EVAL_EFFORT, cli=version, jobs=trial.JOBS,
                timeout=trial.TIMEOUT, limits=trial.LIMITS, calls=usage["model_calls"], usage=usage,
                elapsed_ms=round((time.monotonic() - started) * 1000), errors=sorted(set(errors)),
                source_hash=digest(files), files=files, schema_hash=digest(SCHEMA), actions=actions)


def main():
    if sys.argv[1:] == ["--manifest"]:
        result = manifest()
    elif sys.argv[1:] == ["--offline"]:
        result = asyncio.run(run(REQUEST, offline=True))
    elif len(sys.argv) == 1:
        result = asyncio.run(run(json.load(sys.stdin)))
    else:
        raise ValueError("未知参数")
    # 模型错误以结构化报告返回，保留已消费的预算、成功和失败首答；调用方必须拒绝 errors 非空的实验。
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, KeyError, SyntaxError, RecursionError):
        sys.exit("OPTIMIZER_INVALID_REQUEST_OR_EVIDENCE")
