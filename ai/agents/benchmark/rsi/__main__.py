"""python -B -m benchmark.rsi：单次 JSON 输入，单次 JSON 回执；无网络和运行库写入。"""

import json
import sys

from benchmark.score import compare
from travel.advisor import InvalidSuggestion, guard
from travel.common import digest
from travel.interpret import QUESTIONS, SCHEMA

from .cases import ARCHIVE, ROOT, archive, challenge, target
from .proposal import source_pair


def _run(validate, case):
    # 使用线上 Schema 和判定函数；保持回答不变，禁止把整答被拒当成修好单个字段。
    try:
        value = guard(SCHEMA, case["answer"], lambda slots: validate(case["text"], slots))
    except InvalidSuggestion:
        return None
    ids = {message: field for field, message in QUESTIONS.items()}
    return dict(fields=value["fields"], clarify=[ids[q] for q in value["questions"]])


def _grade(case, result):
    issues = compare("mandates", case["expect"], result)
    # 手工编排的对照还要求不多问、不靠全部转人工蒙混通过；历史题沿用原判分。
    if case["split"] != "regression" and result and set(result["clarify"]) - set(case["expect"]["clarify"]):
        issues.append("unexpected_question")
    if result is None:
        return False, "整答拒绝"
    if case["split"] == "regression":
        label = "通过" if not issues else "、".join(issues)
    else:
        label = _display(result)
    return not issues, label


def _display(value):
    fields = value["fields"]
    parts = [f"预算 {fields['budget']} 分" if "budget" in fields else "未填预算"]
    if "seat_type" in fields:
        parts.append(f"席别 {fields['seat_type']}")
    if value["clarify"]:
        parts.append("须确认 " + "、".join(value["clarify"]))
    return "；".join(parts)


def evaluate(case, baseline, candidate):
    original = _run(baseline, case)
    after = _run(candidate, case)
    before_ok, before_msg = _grade(case, original)
    after_ok, after_msg = _grade(case, after)
    expected = "符合原题全部断言" if case["split"] == "regression" else _display(case["expect"])
    return dict(id=case["id"], split=case["split"], label=case["label"], expected=expected,
                before=before_ok, after=after_ok, baseline=before_msg, candidate=after_msg)


def replay(payload):
    feedback = target(payload)
    suite = [feedback, *challenge(payload["evidence"]["unit"]), *archive()]
    # 题集和评测实现先冻结；候选生成器仅获得策略名，不读答案、原文或预算金额。
    rules = ["travel/advisor.py", "travel/budget_evidence.py", "benchmark/score.py",
             "benchmark/rsi/cases.py", "benchmark/rsi/__main__.py"]
    fingerprint = digest([ARCHIVE, suite, [(name, (ROOT / name).read_text("utf-8")) for name in rules]])
    baseline, candidate, source = source_pair(payload["strategy"])
    original = _run(baseline, feedback)
    if not original or original["fields"].get("budget") != payload["checked_budget"]:
        raise ValueError("脱敏语义还原无法复现校验后的输出")
    rows = [evaluate(case, baseline, candidate) for case in suite]
    return dict(schema=1, suite_hash=fingerprint, rows=rows, **source)


if __name__ == "__main__":
    try:
        print(json.dumps(replay(json.load(sys.stdin)), ensure_ascii=False))
    except (ValueError, OSError, KeyError, TypeError, SyntaxError):
        # 错误输出不得透传 payload、文件内容或采集数据。
        sys.exit("同行回放失败：反馈、源版本或冻结数据不符合约定")
