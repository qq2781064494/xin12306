"""有意独立于评分器。一次题目一次 CLI 请求，只记录结构化最终答复和用量。"""

import argparse
import asyncio
import json
import time
from pathlib import Path

from jsonschema import Draft202012Validator

from travel.advisor import DECISION, INSTRUCTION, decision_schema, with_timing
from travel.common import digest, iso
from travel.interpret import SCHEMA, PROMPT
from travel.providers import EVAL_MODEL, ModelError, evaluation_client
from travel.tool_plan import GUIDE, PLAN, plan_schema

from .bank import load, SPLITS
from .audit import cli_version, contract_hash, workflow_hash

CONTRACTS = {"decisions": (INSTRUCTION, DECISION), "mandates": (PROMPT, SCHEMA), "tools": (GUIDE, PLAN)}


async def sample(client, name, payload):
    prompt, schema = CONTRACTS[name]
    row = dict(input_hash=digest(payload), contract_hash=contract_hash(name, CONTRACTS),
               workflow_hash=workflow_hash())
    start = time.monotonic()
    try:
        # 只发送匿名 input。题号、期望、评分标准、所有者和邻题都不参与推理。
        # 题面指纹只绑定原始输入；线上派生的等待时间由工作流指纹单独约束。
        request = with_timing(payload) if name == "decisions" else payload
        if name == "decisions":
            schema = decision_schema(request)
        elif name == "tools":
            schema = plan_schema(request)
        row["schema_hash"] = digest(schema)
        reply = await client.complete(prompt, request, schema)
        row.update(input_tokens=reply.input_tokens, cached_input_tokens=reply.cached_input_tokens,
                   output_tokens=reply.output_tokens)
        answer = json.loads(reply.text)
        if Draft202012Validator(schema).is_valid(answer):
            row["prediction"] = answer
        else:
            row["error"] = "INVALID_SCHEMA"
    except ModelError as exc:
        row["error"] = exc.code
    except (ValueError, RecursionError):
        row["error"] = "INVALID_JSON"
    return dict(row, elapsed_ms=round((time.monotonic() - start) * 1000))


async def collect(args):
    items = [item for item in load(args.suites) if item["split"] == args.split]
    if args.ids:
        items = [item for item in items if item["id"] in args.ids]
        if {item["id"] for item in items} != set(args.ids):
            raise SystemExit("指定题号不在当前集合")
    if not items:
        raise SystemExit("本次没有选中题目")
    # 固化调用版本与排队设置，不能把并发、超时造成的失败归咎于语义理解。
    version = await cli_version()
    limit = asyncio.Semaphore(args.jobs)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf8") as stream:
        async def one(item):
            async with limit:
                cap = item["task"]["budget"]
                client = evaluation_client(args.model, min(args.timeout, cap["seconds"]))
                started = iso(time.time())
                row = await sample(client, item["suite"], item["input"])
            row.update(id=item["id"], mode="MODEL", provider=client.provider, model=client.model, at=started,
                       reasoning_effort=client.reasoning_effort,
                       cli=version, timeout=client.timeout, jobs=args.jobs, model_calls=1)
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            print(item["id"], row.get("error", "OK"), row["elapsed_ms"], flush=True)
        await asyncio.gather(*(one(item) for item in items))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suites", nargs="+", choices=CONTRACTS, default=list(CONTRACTS))
    parser.add_argument("--split", choices=SPLITS, default="dev")
    parser.add_argument("--ids", nargs="+")
    parser.add_argument("--model", default=EVAL_MODEL)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=2)
    parser.add_argument("--output", required=True, type=Path)
    asyncio.run(collect(parser.parse_args()))
