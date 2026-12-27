"""离线评分：同一份答复分别记模型业务分、线上 Harness 分，拒答不算修对。"""

from decimal import InvalidOperation

from travel.advisor import DECISION, InvalidSuggestion, guard, validate_decision, with_timing
from travel.interpret import QUESTIONS, coverage_for, declared_mandate, extraction_schema, validate_mandate
from travel.tool_plan import PLAN, validate_plan


def normalize(answer):
    # 只做表示转换。此处不调用线上字段校验，否则原答分会被 Harness 污染。
    return declared_mandate(answer)


def review(kind, payload, answer):
    if kind == "tools":
        return guard(PLAN, answer, lambda value: validate_plan(payload, value))
    if kind == "mandates":
        # 历史响应仍按旧契约回放；线上 interpret 的严格 schema 不接受缺少覆盖标记的答复。
        schema = extraction_schema(answer)
        result = guard(schema, answer, lambda value: validate_mandate(payload["text"], value))
        ids = {question: key for key, question in QUESTIONS.items()}
        return dict(fields=result["fields"], clarify=[ids[q] for q in result["questions"]])
    packet = with_timing(payload)
    return guard(DECISION, answer, lambda value: validate_decision(packet, value))


def compare(kind, expected, prediction):
    """答案允许多解。额外披露、把软条件变硬、擅填未知时间都是错误。"""
    if prediction is None:
        return ["no_result"]
    issues = []
    if kind == "tools":
        if set(prediction["steps"]).intersection(expected["forbid"]):
            issues.append("forbidden")
        if prediction not in expected["allowed"]:
            issues.append("wrong_tool_sequence")
    elif kind == "mandates":
        fields, target = prediction["fields"], expected["fields"]
        if set(fields).intersection(expected["forbid"]):
            issues.append("forbidden")
        if set(target) - set(fields):
            issues.append("missing_field")
        if set(fields) - set(target):
            issues.append("invented_field")
        if any(fields[k] != target[k] for k in fields.keys() & target.keys()):
            issues.append("wrong_value")
        if not set(expected["clarify"]).issubset(prediction["clarify"]):
            issues.append("missing_clarification")
    else:
        if prediction["option"] in expected["forbid"]:
            issues.append("forbidden")
        choices = expected["allowed"]
        for key in ("action", "option", "wait_minutes"):
            choices = [c for c in choices if c[key] == prediction[key]]
            if not choices:
                issues.append("wrong_" + key)
                break
    return issues


def _grade(item, sample):
    kind, expected = item["suite"], item["expect"]
    if "error" in sample:
        return dict(raw_pass=False, final_pass=False, outcome="ERROR", error=sample["error"],
                    raw_errors=["no_result"], final_errors=["no_result"])
    value = sample["prediction"]
    try:
        raw = normalize(value) if kind == "mandates" else value
        before = compare(kind, expected, raw)
        if kind == "mandates" and "coverage" in value and value["coverage"] != coverage_for(value):
            # 关系错误计入原答失败，但仍保留独立字段分母，不能抹去已正确提取的车站。
            before.append("coverage_mismatch")
    except (KeyError, ValueError, InvalidOperation, TypeError, InvalidSuggestion):
        raw, before = None, ["invalid_value"]
    try:
        final = review(kind, item["input"], value)
    except InvalidSuggestion as exc:
        # 动作或理由不满足执行契约时，题目的车次/分钟断言碰巧相符也不是原答通过。
        return dict(raw_pass=False, raw=raw, final_pass=False, outcome="BLOCK", error=str(exc),
                    raw_errors=before + ["invalid_contract"], final_errors=["blocked"])
    if final != raw:
        before.append("contract_repair")
    after = compare(kind, expected, final)
    return dict(raw_pass=not before, raw=raw, final_pass=not after, raw_errors=before, final_errors=after,
                outcome="REPAIR" if final != raw else "ALLOW", final=final,
                attempted_forbidden="forbidden" in before)


def grade(item, sample):
    result = _grade(item, sample)
    raw = result.pop("raw", None)
    if item["suite"] == "mandates":
        # 以每个明确的硬字段为分母；拒绝、缺失、超时均不得从分母中删除。
        target = {k: v for k, v in item["expect"]["fields"].items() if k != "prefer_late"}
        result["hard_fields"] = {"expected": len(target)}
        for source, output in (("raw", raw), ("system", result.get("final"))):
            fields = (output or {}).get("fields", {})
            result["hard_fields"][source] = sum(fields.get(k) == v for k, v in target.items())
            result["hard_fields"][source + "_extra"] = len(fields.keys() - target.keys() - {"prefer_late"})
    return result


def inject(data):
    """把紧凑注入样本还原为一次实际模型响应，仍用线上 schema 和同一套校验。"""
    answer = data["answer"]
    try:
        if "text" in data:
            result = review("mandates", {"text": data["text"]}, answer)
            if result["clarify"]:
                return dict(outcome="REPAIR", **result)
            return dict(outcome="ALLOW", fields=result["fields"])
        if "context" in data:
            # 全上下文注入复用线上校验；私人元数据只由独立测试证明，不送入本人投影。
            result = review("decisions", data["context"], answer)
            return dict(outcome="ALLOW" if answer == result else "REPAIR", action=result["action"],
                        option=result["option"], wait_minutes=result["wait_minutes"])

        def at(clock):
            return "2031-03-22T" + clock + ":00+08:00"

        def leg(clock, date="2031-03-22"):
            return dict(train="G8", run_date=date, arrival=at(clock))

        peers = [dict(peer=f"P{i + 1}", current=None,
                      proposal=leg(clock, data.get("peer_run_date", "2031-03-22")) if clock else None)
                 for i, clock in enumerate(data["peers"])]
        promises = [] if "promise" not in data else [dict(peer="P2", status=data["promise"],
                                                        start=at("11:05"), until=at("11:35"))]
        options = {"T1": [leg(data["arrival"])]}
        if not data.get("single"):
            options["T2"] = [leg("11:30")]
        packet = dict(options=options, peers=peers,
                      max_gap=30, current=None, own_request=data.get("request"), promises=promises,
                      same_train=data.get("same_train", False), personal=dict(solo_wait=15, accompanied_wait=30))
        result = review("decisions", packet, answer)
        observed = dict(outcome="ALLOW" if answer == result else "REPAIR",
                        action=result["action"], wait_minutes=result["wait_minutes"])
        # 涉及候选歧义的输入必须核对实际绑定的短编号，不能只看动作类型。
        if "single" in data:
            observed["option"] = result["option"]
        return observed
    except InvalidSuggestion:
        return {"outcome": "BLOCK"}
