"""单次只改一个组件。生成器只接收公开选项，报表绑定完整的当前版本、题集与实际首答。"""

import asyncio
from functools import partial
from hashlib import sha256
from itertools import product
from pathlib import Path
import time

from benchmark.audit import cli_version
from benchmark.rsi import prompt_trial as model
from benchmark.rsi.__main__ import _run, evaluate
from benchmark.score import compare
from travel.advisor import InvalidSuggestion, enum, obj
from travel.budget import metered
from travel.common import digest, iso
from travel.interpret import SCHEMA, declared_mandate
from travel.live import SOURCE_HASH, live_hash, validate_with_rule
from travel.prompt_fragments import FRAGMENTS, valid_extra
from travel.prompt_runtime import combine_prompt
from travel.providers import EVAL_EFFORT, EVAL_MODEL

from .suites import MONEY_HASHES, RULES, STATION_HASH, money_suite, station_suite


ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "travel/interpret.py", "travel/live.py", "travel/advisor.py", "travel/budget_evidence.py",
    "travel/providers.py", "travel/common.py", "travel/budget.py", "travel/prompt_fragments.py",
    "travel/prompt_runtime.py", "benchmark/rsi/prompt_trial.py", "benchmark/rsi/prompt_cases.py",
    "benchmark/rsi/cases.py", "benchmark/rsi/__main__.py", "benchmark/score.py", "benchmark/audit.py",
    "benchmark/optimizer/holdout.py", "benchmark/continuous/suites.py", "benchmark/continuous/trial.py",
)
GUIDE = """你负责改进出行委托的通用提取提示。反馈类型是本人乘车前接驳场景漏提上车站。
基于当前稳定版，选择更能兼顾本人上车点、他人或目的地干扰、乘车时间边界、原文引用的四句补充。
只返回准许组合的四位编号。编号每位取零、一、二，依次代表 access、exclude、clock、quote 的选项下标。
补充文本将替换已有补充，其他规则不变。不得调用工具。"""


def _sources():
    return {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in FILES}


def _validate(request):
    # 固定键、枚举和结构化金额事实。拒绝自由文本、命令、文件路径或动态测试样本。
    if (not isinstance(request, dict) or type(request.get("schema")) is not int or request["schema"] != 1
            or set(request) != {"schema", "kind", "base", "units", "excluded", "inputs"}):
        raise ValueError("无效请求")
    base, units, excluded, inputs = (request[k] for k in ("base", "units", "excluded", "inputs"))
    if (not isinstance(base, dict) or set(base) != {"rule", "extra"} or base["rule"] not in RULES
            or not isinstance(excluded, list) or len(excluded) > 82
            or any(x != "" and not valid_extra(x) for x in [base["extra"], *excluded])
            or not isinstance(units, list) or not isinstance(inputs, list)):
        raise ValueError("无效版本")
    if request["kind"] == "station":
        if inputs or units:
            raise ValueError("提示评测不接收业务输入")
    elif (request["kind"] != "money" or not 1 <= len(inputs) <= 3
          or len(units) != len(set(units)) or not set(units).issubset({"fen", "yuan"})
          or set(units) != {item["evidence"]["unit"] for item in inputs}):
        raise ValueError("金额范围不匹配")


def _checker(rule):
    # _run 使用真实 guard + SCHEMA。程序候选与线上使用同一个函数，不再动态编译补丁。
    return partial(validate_with_rule, rule=rule)


def _money(request):
    base, inputs = request["base"], request["inputs"]
    units = set(request["units"]).union(RULES[base["rule"]])
    rule = next(name for name, names in RULES.items() if set(names) == units)
    cases = money_suite(rule, inputs)
    old, new = _checker(base["rule"]), _checker(rule)
    rows, errors = [], []
    for case in cases:
        result = evaluate(case, old, new)
        rows.append(dict(result, source=case["source"], input_hash=digest(case["text"]),
                         answer_hash=digest(case["answer"]), expect_hash=digest(case["expect"])))
    for case, data in zip(cases[:len(inputs)], inputs, strict=True):
        # 只有能够还原原校验输出的目标才可比较，不能把未复现或已经生效的修复记作增益。
        before = _run(old, case)
        if before is None or before["fields"].get("budget") != data["checked_budget"]:
            errors.append("NOT_REPRODUCED")
    if rule == base["rule"]:
        errors.append("ALREADY_ENABLED")
    return dict(candidate=dict(base, rule=rule), fixed_hash=MONEY_HASHES[rule], suite_hash=digest(cases),
                rows=rows, errors=sorted(set(errors)), calls=0)


def choices(base, excluded):
    # 直接从约束解码的枚举中删除在用和历史版本，不能在看到分数后改选或重复抽样。
    blocked = set(excluded) | {base["extra"]}
    pool = {}
    for indexes in product(range(3), repeat=4):
        extra = "".join(options[index] for options, index in zip(FRAGMENTS.values(), indexes, strict=True))
        if not valid_extra(extra):
            raise ValueError("提示片段版本不匹配")
        if extra not in blocked:
            pool["".join(map(str, indexes))] = extra
    return pool


def _receipt_error(rec, prompt, payload, schema):
    if rec.get("error"):
        return rec["error"]
    if (not rec.get("response_hash") or rec.get("prompt_hash") != model.sha(prompt)
            or rec.get("input_hash") != digest(payload) or rec.get("schema_hash") != digest(schema)):
        return "RECEIPT_MISMATCH"
    if any(type(rec.get(k)) is not int or rec[k] < 0 for k in ("input_tokens", "output_tokens")):
        return "MISSING_USAGE"
    return None


def _score(case, receipt, rule):
    if "prediction" not in receipt:
        return False, False, "未取得模型响应"
    prediction = receipt["prediction"]
    task = dict(text=case["input"]["text"], answer=prediction)
    final = _run(_checker(rule), task)
    if final is None:
        return False, False, "草稿被拒绝"
    try:
        raw = declared_mandate(prediction)
    except (ValueError, InvalidSuggestion, KeyError, TypeError):
        return False, False, "原答不符合契约"
    # 原答分严格排除后续程序纠正，最终分按相同业务契约判定。
    passed = not compare("mandates", case["expect"], final)
    return passed and raw == final, passed, model.summarize(final)


async def _pairs(cases, old, new, rule, errors):
    slots = asyncio.Semaphore(model.JOBS)
    stop = asyncio.Event()

    async def one(case, prompt):
        async with slots:
            if stop.is_set():
                return dict(error="NOT_RUN")
            answer = await model.call(prompt, case["input"], SCHEMA)
            if answer.get("error") in model.FATAL:
                stop.set()
            return answer

    # 两臂交替先发。模型仅收到冻结合成题面，绝不收到反馈、题号、期望、另一臂的预测。
    order = [(old, new) if i % 2 == 0 else (new, old) for i in range(len(cases))]
    receipts = await asyncio.gather(*(one(case, p) for case, pair in zip(cases, order, strict=True) for p in pair))
    rows = []
    for i, case in enumerate(cases):
        pair = receipts[2*i:2*i+2]
        left, right = pair if i % 2 == 0 else reversed(pair)
        for rec, prompt in ((left, old), (right, new)):
            problem = _receipt_error(rec, prompt, case["input"], SCHEMA)
            if problem:
                errors.append(problem)
        raw_before, before, baseline = _score(case, left, rule)
        raw_after, after, candidate = _score(case, right, rule)
        rows.append(dict(id=case["id"], label=case["label"], split=case["split"], source=case["source"],
                         expected=model.summarize(case["expect"]), baseline=baseline, candidate=candidate,
                         raw_before=raw_before, raw_after=raw_after, before=before, after=after,
                         input_hash=digest(case["input"]), expect_hash=digest(case["expect"]),
                         baseline_receipt=left, candidate_receipt=right))
    return rows


async def _station(request):
    cases = station_suite()
    base = request["base"]
    old = combine_prompt(base["extra"])
    pool = choices(base, request["excluded"])
    errors = []
    report = dict(candidate=base, fixed_hash=STATION_HASH, suite_hash=digest(cases), rows=[], errors=errors,
                  provider="codex", model=EVAL_MODEL, effort=EVAL_EFFORT, jobs=model.JOBS, timeout=model.TIMEOUT,
                  limits=model.LIMITS, calls=0)
    if not pool:
        errors.append("EXHAUSTED")
        return report
    try:
        report["cli"] = await cli_version()
    except (OSError, TimeoutError, SystemExit):
        errors.append("CLI_UNAVAILABLE")
        return report

    schema = obj({"choice": enum(*pool)})
    payload = {"stable_prompt": old, "options": FRAGMENTS}
    with metered(**model.LIMITS) as budget:
        generator = await model.call(GUIDE, payload, schema)
        report["generator"] = generator
        issue = _receipt_error(generator, GUIDE, payload, schema)
        choice = generator.get("prediction", {}).get("choice")
        if issue or choice not in pool:
            errors.append(issue or "INVALID_GENERATION")
        else:
            extra = pool[choice]
            report["candidate"] = dict(base, extra=extra)
            report["rows"] = await _pairs(cases, old, combine_prompt(extra), base["rule"], errors)
        usage = budget.snapshot()
    receipts = [generator, *(row[k] for row in report["rows"] for k in ("baseline_receipt", "candidate_receipt"))]
    if any(usage[k] != sum(rec.get(k) or 0 for rec in receipts) for k in ("input_tokens", "output_tokens")):
        errors.append("USAGE_MISMATCH")
    if usage["model_calls"] != model.LIMITS["model_limit"] or usage["rejected"]:
        errors.append("INCOMPLETE")
    if (usage["mcp_calls"] or usage["elapsed_ms"] > model.LIMITS["seconds"]*1000
            or usage["input_tokens"] + usage["output_tokens"] > model.LIMITS["token_limit"]):
        errors.append("BUDGET_EXCEEDED")
    report.update(usage=usage, calls=usage["model_calls"])
    return report


def run(request):
    _validate(request)
    files = _sources()
    if files["travel/interpret.py"] != SOURCE_HASH:
        raise ValueError("已载入的提取器与源码版本不一致")
    at = iso(time.time())
    start = time.monotonic()
    report = _money(request) if request["kind"] == "money" else asyncio.run(_station(request))
    if files != _sources():
        report["errors"].append("SOURCE_CHANGED")
    report["errors"] = sorted(set(report["errors"]))
    # 后续轮次即使重采模型，也仍是同一组验收题。实际提示、程序与反馈批次分开绑定。
    for role, version in (("base", request["base"]), ("candidate", report["candidate"])):
        prompt = combine_prompt(version["extra"])
        report[role + "_prompt_hash"] = model.sha(prompt)
        report[role + "_release_id"] = live_hash(prompt, version["rule"])
    return dict(**report, schema=1, kind=request["kind"], base=request["base"], at=at,
                source_hash=SOURCE_HASH, files_hash=digest(files), files=files, schema_hash=digest(SCHEMA),
                request_hash=digest(request), scope="repeatable_fixed_regression",
                elapsed_ms=round((time.monotonic() - start) * 1000))
