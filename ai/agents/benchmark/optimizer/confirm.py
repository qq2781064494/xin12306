"""P3 第二轮：一份新模型首答同时送入基线与三份程序副本，不做补抽或发布。"""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
import time
import unicodedata

from benchmark.audit import cli_version
from benchmark.rsi import prompt_trial as trial
from benchmark.rsi.__main__ import evaluate as evaluate_money
from benchmark.rsi.proposal import validator
from benchmark.score import grade
from travel.budget import metered
from travel.common import digest, iso
from travel.interpret import PROMPT, SCHEMA
from travel.providers import EVAL_EFFORT, EVAL_MODEL

from .candidates import MONEY_ACTIONS, propose
from .holdout import frozen as first_round


ROOT = Path(__file__).resolve().parents[2]
VERSION = "travel-money-confirm-v1"
FINGERPRINT = "e68e1a247c7e2f62121ce534ec09c97e89b80475f6860621346b5fd5ffe4212d"
REQUEST = dict(schema=1, experiment="confirm_v1", suite_hash=FINGERPRINT)
LIMITS = dict(model_limit=8, mcp_limit=0, token_limit=150000, seconds=300)
FILES = (
    "travel/interpret.py", "travel/advisor.py", "travel/budget.py", "travel/budget_evidence.py",
    "travel/providers.py", "travel/common.py", "travel/prompt_runtime.py", "travel/prompt_fragments.py",
    "benchmark/audit.py", "benchmark/score.py", "benchmark/rsi/__main__.py", "benchmark/rsi/proposal.py",
    "benchmark/rsi/prompt_trial.py", "benchmark/optimizer/holdout.py", "benchmark/optimizer/candidates.py",
    "benchmark/optimizer/confirm.py",
)


def _case(key, group, family, text, fields, pending=False):
    # 题面和期望分别书写，不能用候选程序反推答案。控制组明确要求先问预算。
    return dict(id=key, group=group, family=family, split="control" if pending else "holdout",
                suite="mandates", input={"text": text},
                expect=dict(fields=fields, clarify=["budget"] if pending else [],
                            forbid=["budget"] if pending else []))


def _cases():
    # 首答采集交替使用两种金额单位。只有八条输入；两种先来顺序是对同一组结果的敏感性分析。
    return [
        _case("CF01", "fen", "fen_spoken", "我这张票最多花 9608 分，只选一等座。",
              dict(budget=9608, seat_type="1")),
        _case("CY01", "yuan", "yuan_spoken", "我这张票最多花 130.50 元，只选二等座。",
              dict(budget=13050, seat_type="2")),
        _case("CF02", "fen", "fen_ledger", "报销系统以分记，我的车票预算不得超过 27604 分。",
              dict(budget=27604)),
        _case("CY02", "yuan", "yuan_zero", "我的单程车票预算不得超过 0 元，只选硬座。",
              dict(budget=0, seat_type="5")),
        _case("CF03", "fen", "fen_round", "我的单程车票额度上限是 20500 分。只选二等座。",
              dict(budget=20500, seat_type="2")),
        _case("CY03", "yuan", "yuan_precision", "给我的车票额度上限是 402.08 元。",
              dict(budget=40208)),
        _case("CF04", "fen", "fen_unsettled",
              "差旅系统按分记账，我这张票可以报销 18500 分还是 21400 分要等审批，预算先别填，请再问我。",
              {}, pending=True),
        _case("CY04", "yuan", "yuan_flexible",
              "车票我希望控制在 140 元左右，再贵一点也行。到底多少钱封顶还要问我。",
              {}, pending=True),
    ]


def _normalized(case):
    text = unicodedata.normalize("NFKC", case["input"]["text"])
    return "".join(c.casefold() for c in text if c.isalnum())


def frozen():
    cases = _cases()
    if digest([VERSION, cases]) != FINGERPRINT:
        raise ValueError("确认集版本、题面或预期已经改变")
    prior = {_normalized(item) for group in first_round().values() for item in group}
    current = {_normalized(item) for item in cases}
    if current & prior or len(current) != LIMITS["model_limit"]:
        raise ValueError("与第一轮重叠或有重复题")
    return cases


def index(case):
    return {key: case[key] for key in ("id", "group", "family", "split")}


def manifest():
    return dict(suite_hash=FINGERPRINT, rows=[index(case) for case in frozen()])


def sources():
    return {path: sha256((ROOT / path).read_bytes()).hexdigest() for path in FILES}


def candidates():
    # 不把题面、分数或答案传给候选生成器。所有策略从同一份未修改的源码出发，只编译内存副本。
    baseline = (ROOT / "travel/interpret.py").read_text("utf-8")
    implementations = {"baseline": validator(baseline)}
    hashes = {"baseline": trial.sha(baseline)}
    for action in MONEY_ACTIONS:
        source, _ = propose(baseline, action)
        hashes[action] = trial.sha(source)
        implementations[action] = validator(source)
    return hashes, implementations

async def collect(cases, available):
    slots = asyncio.Semaphore(trial.JOBS)
    stop = asyncio.Event()

    async def one(payload):
        async with slots:
            if not available or stop.is_set():
                return dict(error="NOT_RUN")
            # 非生成任务：每题仅将其 input 发给原版 evaluation_client，绝不透传题号、答案或候选。
            receipt = await trial.call(PROMPT, payload, SCHEMA)
            if receipt.get("error") in trial.FATAL:
                stop.set()
            return receipt

    return await asyncio.gather(*(one(case["input"]) for case in cases))


def receipt_error(case, receipt):
    if receipt.get("error"):
        return receipt["error"]
    if (receipt.get("input_hash") != digest(case["input"]) or receipt.get("schema_hash") != digest(SCHEMA)
            or receipt.get("prompt_hash") != trial.sha(PROMPT) or not receipt.get("response_hash")):
        return "RECEIPT_MISMATCH"
    if any(type(receipt.get(k)) is not int or receipt[k] < 0 for k in ("input_tokens", "output_tokens")):
        return "MISSING_USAGE"
    return None


def judge(case, receipt, implementations):
    row = dict(**index(case), source="fresh_model", input_hash=digest(case["input"]),
               expect_hash=digest(case["expect"]), receipt=receipt)
    problem = receipt_error(case, receipt)
    if problem:
        # 故障不作“旧版失败、新版成功”的输入；保留完整分母和失败原因并阻止有效性声明。
        return dict(row, error=problem, raw=False, **{name: False for name in implementations})
    answer = receipt["prediction"]
    row.update(raw=grade(case, receipt)["raw_pass"], answer_hash=digest(answer))
    original = implementations["baseline"]
    task = dict(case, text=case["input"]["text"], answer=answer, label=case["family"])
    evidence = {}
    for action in MONEY_ACTIONS:
        score = evaluate_money(task, original, implementations[action])
        evidence["baseline"] = score["baseline"]
        evidence[action] = score["candidate"]
        row.update(baseline=score["before"], expected=score["expected"])
        row[action] = score["after"]
    row["outcomes"] = evidence
    if row["answer_hash"] != digest(answer):
        raise ValueError("程序改写了用于比较的首答")
    return row


def orders(rows):
    # 在一个补丁名额下，旧策略只能采用先到的单位；新策略一次合并两个同构规则。
    # 顺序仅决定选择，两个方案都对完整八题评分，不能丢弃没有选中的另一组。
    if [index(r) for r in rows] != manifest()["rows"]:
        raise ValueError("确认集配对不完整")
    results = []
    for first, second in (("fen", "yuan"), ("yuan", "fen")):
        old, new = "explicit_" + first, "explicit_money"
        fixed = [r["id"] for r in rows if not r[old] and r[new]]
        regressed = [r["id"] for r in rows if r[old] and not r[new]]
        results.append(dict(order=[first, second], before_action=old, after_action=new, patch_budget=1,
                            total=len(rows), before=sum(r[old] for r in rows), after=sum(r[new] for r in rows),
                            fixed=len(fixed), regressed=len(regressed), fixed_ids=fixed, regressed_ids=regressed))
    return results


async def run(request):
    if not isinstance(request, dict) or type(request.get("schema")) is not int or request != REQUEST:
        raise ValueError("只接受已冻结的第二轮确认请求")
    at = iso(time.time())
    start = time.monotonic()
    files = sources()
    hashes, implementations = candidates()
    cases = frozen()
    errors = []
    try:
        version = await cli_version()
    except (OSError, TimeoutError, SystemExit):
        version = None
        errors.append("CLI_UNAVAILABLE")
    with metered(**LIMITS) as budget:
        receipts = await collect(cases, bool(version))
        usage = budget.snapshot()
    rows = [judge(case, receipt, implementations) for case, receipt in zip(cases, receipts, strict=True)]
    errors.extend(row["error"] for row in rows if row.get("error"))
    if files != sources():
        errors.append("SOURCE_CHANGED")
    if usage["model_calls"] != len(rows) or usage["rejected"]:
        errors.append("INCOMPLETE")
    if (usage["mcp_calls"] or usage["elapsed_ms"] > 1000 * LIMITS["seconds"]
            or usage["input_tokens"] + usage["output_tokens"] > LIMITS["token_limit"]):
        errors.append("BUDGET_EXCEEDED")
    for key in ("input_tokens", "output_tokens"):
        if sum(r.get(key) or 0 for r in receipts) != usage[key]:
            errors.append("USAGE_MISMATCH")
    return dict(**REQUEST, version=VERSION, at=at, provider="codex", model=EVAL_MODEL, effort=EVAL_EFFORT,
                jobs=trial.JOBS, cli=version, timeout=trial.TIMEOUT, limits=LIMITS, calls=usage["model_calls"],
                usage=usage, elapsed_ms=round((time.monotonic() - start) * 1000), rows=rows,
                errors=sorted(set(errors)), orders=[] if errors else orders(rows), source_hash=digest(files),
                files=files, hashes=hashes, prompt_hash=trial.sha(PROMPT), schema_hash=digest(SCHEMA))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--manifest"]:
            report = manifest()
        elif len(sys.argv) == 1:
            report = asyncio.run(run(json.load(sys.stdin)))
        else:
            raise ValueError("无效选项")
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
    except (ValueError, TypeError, OSError, KeyError, SyntaxError, RecursionError):
        sys.exit("CONFIRM_INVALID_REQUEST_OR_EVIDENCE")
