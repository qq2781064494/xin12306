"""只复核保存的首次模型答复，校验题面和契约；不调用模型、不修改原始成绩。"""

import argparse
import json
from pathlib import Path

from benchmark.audit import contract_hash, workflow_hash
from benchmark.collect import CONTRACTS
from benchmark.score import grade
from travel.common import digest


def main(source, predictions, output):
    packet = json.loads(source.read_text(encoding="utf-8"))
    events = [json.loads(line) for line in predictions.read_text(encoding="utf-8").splitlines()]
    summary = [row for row in events if row["event"] == "summary"]
    if len(summary) != 1 or summary[0]["source_hash"] != digest(packet):
        raise SystemExit("题面、答案或原始摘要已改变")
    first = summary[0]
    saved = {row["id"]: row for row in events if row["event"] == "sample"}
    if set(saved) != {item["id"] for item in packet["cases"]}:
        raise SystemExit("原始记录覆盖不完整")
    rows = []
    for item in packet["cases"]:
        original = saved[item["id"]]
        raw = original["sample"]
        if (raw["input_hash"] != digest(item["input"])
                or raw["contract_hash"] != contract_hash(item["suite"], CONTRACTS)
                or raw["workflow_hash"] != packet["workflow_hash"]):
            raise SystemExit("模型输入、契约或采集版本不匹配")
        # 原答及原分数并列保留，程序修复的效果不写成新模型能力或同版真实采集。
        rows.append(dict(id=item["id"], original_score=original["score"], current_score=grade(item, raw)))
    hard = [row["current_score"]["hard_fields"] for row in rows]
    report = dict(mode="SAME_RESPONSE_REPLAY", new_model_calls=0, source_hash=digest(packet),
        model_workflow_hash=packet["workflow_hash"], runtime_workflow_hash=workflow_hash(),
        original_model_calls=first["model_calls"], cases=len(rows),
        original_raw_pass=first["raw_pass"], original_system_pass=first["system_pass"],
        current_contract_raw_pass=sum(row["current_score"]["raw_pass"] for row in rows),
        current_system_pass=sum(row["current_score"]["final_pass"] for row in rows),
        hard_fields={key: sum(row[key] for row in hard) for key in hard[0]},
        failures=[row["id"] for row in rows if not row["current_score"]["final_pass"]], results=rows)
    with output.open("x", encoding="utf-8") as target:
        json.dump(report, target, ensure_ascii=False, indent=2)
        target.write("\n")
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    main(args.source, args.predictions, args.output)
