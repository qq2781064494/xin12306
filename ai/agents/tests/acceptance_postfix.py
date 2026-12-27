"""独立固定补充题首次采集；复用正式模型契约和评分，不修改运行时或题库分数。"""

import argparse
import asyncio
import json
from pathlib import Path

from benchmark.audit import cli_version, workflow_hash
from benchmark.bank import load
from benchmark.collect import sample
from benchmark.score import grade
from travel.common import digest
from travel.providers import EVAL_EFFORT, EVAL_MODEL, evaluation_client


async def main(output, source=None):
    source = source or Path(__file__).with_name("postfix_acceptance.json")
    packet = json.loads(source.read_text(encoding="utf-8"))
    actual = workflow_hash()
    if actual != packet["workflow_hash"]:
        raise SystemExit("补充验收需要已冻结实现")
    rows = packet["cases"]
    if len({row["id"] for row in rows}) != len(rows):
        raise SystemExit("补充题重复")
    if packet.get("novel_inputs_required"):
        # 先查正式库和已用补充题，防止再次把旧输入误记成新验收；这些信息不发送模型。
        known = {digest(item["input"]) for item in load()}
        prior = json.loads(Path(__file__).with_name("postfix_acceptance.json").read_text(encoding="utf-8"))
        known.update(digest(item["input"]) for item in prior["cases"])
        for item in rows:
            key = digest(item["input"])
            if key in known:
                raise SystemExit("补充验收包含已经使用的输入")
            known.add(key)
    output.parent.mkdir(parents=True, exist_ok=True)
    # 先保留本轮文件，首次错误也逐题落盘。运行端只收到匿名input，expect仅用于请求完成后的评分。
    with output.open("x", encoding="utf-8") as stream:
        version = await cli_version()
        report = dict(kind="postfix_unseen_first", workflow_hash=actual, source_hash=digest(packet),
                      model=EVAL_MODEL, reasoning_effort=EVAL_EFFORT, cli=version, results=[])
        for item in rows:
            prediction = await sample(evaluation_client(timeout=90), item["suite"], item["input"])
            evaluated = grade(item, prediction)
            row = dict(id=item["id"], skill=item["skill"], sample=prediction, score=evaluated)
            report["results"].append(row)
            # 输出一份进度事件，异常退出仍能看到已执行的首答，绝不覆盖原记录重抽。
            stream.write(json.dumps(dict(event="sample", **row), ensure_ascii=False) + "\n")
            stream.flush()
            print(item["id"], evaluated["outcome"], evaluated["final_pass"], flush=True)
        report.update(raw_pass=sum(r["score"]["raw_pass"] for r in report["results"]),
                      system_pass=sum(r["score"]["final_pass"] for r in report["results"]),
                      attempted=len(rows), model_calls=len(rows))
        hard = [r["score"]["hard_fields"] for r in report["results"] if "hard_fields" in r["score"]]
        if hard:
            report["hard_fields"] = {key: sum(row[key] for row in hard) for key in hard[0]}
        stream.write(json.dumps(dict(event="summary", **report), ensure_ascii=False) + "\n")
    if report["system_pass"] != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path, help="显式冻结的补充题；默认保留原v17题面")
    args = parser.parse_args()
    asyncio.run(main(args.output, args.source))
