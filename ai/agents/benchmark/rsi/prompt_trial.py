"""接驳漏站的固定预算实验。无用户原文、无外部工具，生成一次，首次结果全部保留。"""

import asyncio
import hashlib
from itertools import product
import json
import sys
import time

from jsonschema import Draft202012Validator

from benchmark.audit import cli_version
from benchmark.score import grade
from travel.advisor import enum, obj
from travel.budget import metered
from travel.common import digest, iso
from travel.interpret import PROMPT, SCHEMA
from travel.prompt_fragments import FRAGMENTS
from travel.prompt_runtime import BASE_HASH, combine_prompt
from travel.providers import EVAL_EFFORT, EVAL_MODEL, ModelError, evaluation_client

from .cases import ARCHIVE, ROOT
from .prompt_cases import frozen


# 生成器只看失败类型和原有通用提示。生成 JSON 槽位的枚举值均为已允许的短句，
# 不给题号、原话、站名、正确值、评测结果，禁止追加任意字符串。
REQUEST = {"schema": 1, "problem": "start_missing", "signal": "pretrip_access", "base_hash": BASE_HASH}
GUIDE = """你是出行草稿提取器的提示编辑。已确认一个问题：列车出发前接驳描述中的本人上车站被遗漏。
请结合原提示，从输出契约限定的中文句子中为每个语义维度生成一句最能解决该通用问题的补充。
四句依次处理接驳终点、排除干扰地点、时间边界和原文证据，前后连贯，保持原有约束。只输出规定的 JSON。"""
GENERATOR = obj({key: enum(*options) for key, options in FRAGMENTS.items()})
LIMITS = dict(model_limit=17, mcp_limit=0, token_limit=300000, seconds=600)
JOBS, TIMEOUT = 3, 90
# 授权、配额和配置错误不可通过换模型或重试掩盖，尚未启动的任务明确记为未执行。
FATAL = {"AUTH", "RATE_LIMIT", "CONFIG", "BAD_REQUEST", "BUDGET", "TOOL_CALL"}


def base():
    return dict(base_prompt=PROMPT, extras=["".join(choices) for choices in product(*FRAGMENTS.values())])


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sources():
    names = ["travel/interpret.py", "travel/advisor.py", "travel/providers.py", "travel/budget.py",
             "travel/prompt_fragments.py", "travel/prompt_runtime.py", "benchmark/score.py",
             "benchmark/rsi/prompt_cases.py", "benchmark/rsi/prompt_trial.py", "benchmark/rsi/cases.py"]
    return digest([(name, hashlib.sha256((ROOT / name).read_bytes()).hexdigest()) for name in names])


async def call(prompt, data, schema):
    """采集和判分分离。合法 Schema 的首答全部留存，错误正文只记摘要和分类。"""
    start = time.monotonic()
    receipt = dict(at=iso(time.time()), prompt_hash=sha(prompt), input_hash=digest(data), schema_hash=digest(schema))
    try:
        reply = await evaluation_client(EVAL_MODEL, TIMEOUT).complete(prompt, data, schema)
        receipt.update(input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                       cached_input_tokens=reply.cached_input_tokens, response_hash=sha(reply.text))
        parsed = json.loads(reply.text)
        if Draft202012Validator(schema).is_valid(parsed):
            receipt["prediction"] = parsed
        else:
            receipt["error"] = "INVALID_SCHEMA"
    except ModelError as exc:
        receipt["error"] = exc.code
    except (ValueError, RecursionError):
        receipt["error"] = "INVALID_JSON"
    return dict(receipt, elapsed_ms=round((time.monotonic() - start) * 1000))


def summarize(value):
    if not value:
        return "未生成可用草稿"
    names = {"start": "上车站", "earliest": "最早", "latest": "最晚", "seat_type": "席别"}
    parts = [f"{names.get(key, key)} {v}" for key, v in value["fields"].items()]
    if value["clarify"]:
        parts.append("需确认 " + "、".join(names.get(key, key) for key in value["clarify"]))
    return "；".join(parts) or "无字段"


def compare_pair(case, baseline, candidate):
    # grade 对同一预测分别执行模型原答评分与线上 guard/validate_mandate，不把程序校正算成原答正确。
    old, new = grade(case, baseline), grade(case, candidate)
    return dict(id=case["id"], split=case["split"], label=case["label"], expected=summarize(case["expect"]),
                baseline=summarize(old.get("final")), candidate=summarize(new.get("final")),
                before=old["final_pass"], after=new["final_pass"],
                raw_before=old["raw_pass"], raw_after=new["raw_pass"],
                input_hash=digest(case["input"]), expect_hash=digest(case["expect"]),
                baseline_receipt=baseline, candidate_receipt=candidate,
                baseline_score=old, candidate_score=new)


async def collect(cases, candidate):
    slots = asyncio.Semaphore(JOBS)
    stop = asyncio.Event()

    async def one(case, prompt):
        async with slots:
            if stop.is_set():
                return dict(error="NOT_RUN")
            answer = await call(prompt, case["input"], SCHEMA)
            if answer.get("error") in FATAL:
                stop.set()
            return answer

    # 预先交替调用顺序，控制某一版本总是先发的时间偏差。无按成绩补抽、挑题或反复改提示。
    arms = [((PROMPT, candidate) if i % 2 == 0 else (candidate, PROMPT)) for i in range(len(cases))]
    answers = await asyncio.gather(*(one(case, prompt) for case, pair in zip(cases, arms) for prompt in pair))
    rows = []
    for i, case in enumerate(cases):
        first, second = answers[2 * i:2 * i + 2]
        rows.append(compare_pair(case, second, first) if i % 2 else compare_pair(case, first, second))
    return rows, sorted({a["error"] for a in answers if "error" in a})


async def run(request):
    if not isinstance(request, dict) or type(request.get("schema")) is not int or request != REQUEST:
        raise ValueError("输入必须是绑定当前版本的接驳漏站信号")
    history, cases = frozen()
    source_hash = sources()
    version = await cli_version()
    profile = dict(provider="codex", model=EVAL_MODEL, effort=EVAL_EFFORT, cli=version,
                   jobs=JOBS, timeout=TIMEOUT, limits=LIMITS)
    suite_hash = digest([history, cases, ARCHIVE, source_hash, profile, REQUEST, GENERATOR, SCHEMA])
    with metered(**LIMITS) as budget:
        generator = await call(GUIDE, {"base_prompt": PROMPT}, GENERATOR)
        if "error" in generator:
            raise ModelError(generator["error"])
        extra = "".join(generator["prediction"][k] for k in FRAGMENTS)
        candidate = combine_prompt(extra)
        rows, errors = await collect(cases, candidate)
        usage = budget.snapshot()
    if source_hash != sources():
        errors.append("SOURCE_CHANGED")
    if usage["model_calls"] != LIMITS["model_limit"] or usage["rejected"]:
        errors.append("INCOMPLETE")
    if usage["elapsed_ms"] > LIMITS["seconds"] * 1000 or usage["input_tokens"] + usage["output_tokens"] > LIMITS["token_limit"]:
        errors.append("BUDGET_EXCEEDED")
    return dict(schema=1, **profile, base_hash=BASE_HASH, candidate_hash=sha(candidate), source_hash=source_hash,
                suite_hash=suite_hash, extra=extra, history=history, calls=usage["model_calls"],
                elapsed_ms=usage["elapsed_ms"], rows=rows, generator=generator, usage=usage,
                evaluation_errors=errors)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--base"]:
            result = base()
        elif not sys.argv[1:]:
            result = asyncio.run(run(json.load(sys.stdin)))
        else:
            raise ValueError("未知参数")
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except ModelError as exc:
        sys.exit("PROMPT_GENERATION_FAILED:" + exc.code)
    except (ValueError, KeyError, TypeError, OSError, StopIteration, RecursionError):
        sys.exit("PROMPT_INVALID_INPUT_OR_EVIDENCE")
