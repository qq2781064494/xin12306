"""离线评测的来源、预算和覆盖审计。所有判断仅用于报告，不回流业务决策。"""

import asyncio
from functools import lru_cache
from pathlib import Path
import re

from travel.advisor import ACTION, CONDITION, CONDITION_GUIDE, REASONS
from travel.common import digest
from travel.providers import EVAL_EFFORT, EVAL_MODEL
from .score import normalize


@lru_cache(maxsize=1)
def workflow_hash():
    # 运行系统、提示组装、回放器和评分代码共同冻结；不包含个人文件、模型输出或题目答案。
    root = Path(__file__).resolve().parents[1]
    modules = sorted(p for folder in ("travel", "benchmark") for p in (root / folder).glob("*.py"))
    return digest([(str(p.relative_to(root)), p.read_text(encoding="utf-8")) for p in modules])


async def cli_version():
    proc = await asyncio.create_subprocess_exec("codex", "--version", stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)
    try:
        version, _ = await asyncio.wait_for(proc.communicate(), 10)
    except TimeoutError:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise SystemExit("Codex CLI 版本检查超时") from None
    if proc.returncode or not version.startswith(b"codex-cli "):
        raise SystemExit("无法确定本机 Codex CLI 版本")
    return version.decode().strip()


def contract_hash(suite, contracts):
    # 故事至少涉及委托、工具规划和决策三个独立模型契约。
    return digest([contracts, CONDITION_GUIDE, CONDITION] if suite == "e2e" else contracts[suite])


def profile_issues(row):
    issues = []
    if (row.get("provider"), row.get("model"), row.get("reasoning_effort")) != ("codex", EVAL_MODEL, EVAL_EFFORT):
        issues.append("MODEL_PROFILE")
    if not re.fullmatch(r"codex-cli [0-9]+(?:[.][0-9]+){2}[-+.A-Za-z0-9]*", str(row.get("cli", ""))):
        issues.append("CLI_VERSION")
    if row.get("workflow_hash") != workflow_hash():
        issues.append("WORKFLOW_VERSION")
    if not row.get("contract_hash"):
        issues.append("MISSING_CONTRACT")
    return issues


def within_budget(item, counts):
    limits = item["task"]["budget"]
    calls = counts.get("model_calls", 1)
    steps = counts.get("steps", 1)
    duration = counts.get("elapsed_ms")
    return (type(calls) is int and 0 <= calls <= limits["model_calls"]
            and type(steps) is int and 0 < steps <= limits["steps"]
            and type(duration) is int and 0 <= duration <= 1000 * limits["seconds"])


def hard_digest(fields, salt):
    # 仅适用于匿名合成题库；不对真实会员资料生成可供公开下载的摘要。
    return digest(["story-hard-v1", salt, {k: v for k, v in fields.items() if k != "prefer_late"}])


def _briefs(payload):
    """只有离线评分器读取脚本标注。每次改约、返程按各自事件核对，不借用其他轮次。"""
    for actor, speech in payload["members"].items():
        yield (-1, actor), speech[1]
    for i, event in enumerate(payload["events"]):
        if event[0] == "return":
            for actor, speech in event[1]["members"].items():
                yield (i, actor), speech[1]
        elif event[0] == "revise":
            yield (i, event[1]), event[4]


def mandate_evidence(item, report):
    if report["mode"] != "MODEL":
        return dict(raw_mandates_ok=None, system_mandates_ok=None)
    checked, raw = [], []
    expected = dict(_briefs(item["input"]))
    for e in report.get("trace", []):
        if e.get("stage") != "model" or e.get("role") != "interpret":
            continue
        fields = expected.pop((e.get("event_index"), e.get("actor")), None)
        if fields is None or not e.get("salt"):
            return dict(raw_mandates_ok=None, system_mandates_ok=None)
        values = [dict(field=k, value=str(v).lower() if isinstance(v, bool) else str(v)) for k, v in fields.items()]
        reference = hard_digest(normalize(dict(items=values, unclear=[]))["fields"], e["salt"])
        raw.append(e.get("raw_hard") == reference)
        checked.append(e.get("checked_hard") == reference)
    if expected:
        return dict(raw_mandates_ok=None, system_mandates_ok=None)
    return dict(raw_mandates_ok=all(raw), system_mandates_ok=all(checked))


def _required_steps(payload):
    """按事件顺序对齐必要观测，不约束求解器的搜索次数、建议顺序或具体合法路径。"""
    owner = next(iter(payload["members"]))
    for i, event in enumerate([["begin", payload]] + payload["events"], start=-1):
        action, *args = event
        if action in ("begin", "return"):
            members = list(args[0]["members"])
            if action == "begin":
                yield i, "create", owner
                for member in members[1:]:
                    yield i, "invite", owner
                    yield i, "accept", member
                yield i, "members", owner
            else:
                yield i, "return", owner
            for member in members:
                yield i, "interpret", member
                yield i, "approve_mandate", member
        elif action == "revise":
            yield i, "interpret", args[0]
            yield i, "approve_mandate", args[0]
        elif action == "sign":
            yield i, "shared", members[0]
            for member in args:
                yield i, "confirm", member
        elif action == "choose":
            for tag in ("options", "baseline", "choose"):
                yield i, tag, args[0]
        elif action in ("answer", "withdraw"):
            yield i, "commitments", args[0]
            yield i, action, args[0]
        elif action == "visibility":
            yield i, "check_visibility", args[0]
            yield i, "check_private", args[0]
        elif action == "complete":
            for member in args:
                yield i, action, member
        elif action in ("old-sign", "outsider", "grant", "refresh", "pause", "resume", "leave"):
            yield i, {"old-sign": "confirm", "outsider": "foreign_access", "grant": "access"}.get(action, action), args[0]
        elif action == "read":
            yield i, "checkpoint", args
        elif action != "run":
            yield i, "simulation", action


def _decision_valid(e, members):
    if (e["actor"] not in members or type(e["matched"]) is not bool
            or e.get("round") not in (1, 2) or not isinstance(e.get("targets", []), list)
            or any(t not in members or t == e["actor"] for t in e.get("targets", []))):
        return False
    if e.get("round") == 2 and e["checked_action"] == "ASK_COMMITMENT" and "recipient" not in e:
        return False
    if "recipient" in e:
        if e.get("round") != 2:
            return False
        if e["action"] == "ASK_COMMITMENT":
            if (not re.fullmatch(r"P[1-4]", e["recipient"]) or e.get("requested_target") not in members
                    or e["requested_target"] == e["actor"]
                    or e["matched"] and e.get("targets") != [e["requested_target"]]):
                return False
        elif e["recipient"]:
            return False
    for prefix in ("", "checked_"):
        if e[prefix + "action"] not in ACTION["enum"] or e[prefix + "basis"] not in REASONS:
            return False
        wait, option = e[prefix + "wait_minutes"], e[prefix + "option"]
        if wait is not None and type(wait) is not int:
            return False
        if option is not None and not re.fullmatch(r"T[1-9][0-9]*", option):
            return False
    repaired = sorted(k for k in ("action", "option", "wait_minutes", "basis") if e[k] != e["checked_" + k])
    if repaired != e.get("corrected_fields", []):
        return False
    if e["matched"]:
        if (not e["checked_option"] or e["source"] != ("CORRECTED" if repaired else "MODEL")
                or type(e["revision"]) is not int or e["revision"] < 1):
            return False
        if e["checked_action"] in ("COUNTER", "ASK_COMMITMENT") and not e.get("targets"):
            return False
    return True


def _story_valid(item, row):
    counts, trace, payload = row["metrics"], row["trace"], item["input"]
    calls = [e for e in trace if e["stage"] == "model"]
    events = payload["events"]
    for key in ("steps", "completed_events", "model_calls", "simulated_searches", "simulated_submissions",
                "simulated_order_checks", "mcp_calls", "elapsed_ms", "rejected", "repairs"):
        if type(counts[key]) is not int or counts[key] < 0:
            return False
    if (row.get("ticketing") != "SIMULATED" or counts["mcp_calls"] != 0 or len(calls) != counts["model_calls"]
            or len(trace) - len(calls) != counts["steps"] or counts["completed_events"] > len(events)
            or counts["repairs"] != sum(bool(e.get("corrected_fields")) for e in calls)
            or counts["rejected"] != sum(e.get("error") == "MODEL_INVALID_RESPONSE" for e in calls)):
        return False
    for key in ("input_tokens", "cached_tokens", "output_tokens"):
        values = [e[key] for e in calls if e.get(key) is not None]
        if (any(type(n) is not int or n < 0 for n in values)
                or type(counts[key]) is not int or counts[key] != sum(values)):
            return False
    first = counts.get("first_ms")
    if (first is not None and (type(first) is not int or not 0 <= first <= counts["elapsed_ms"])
            or counts["cached_tokens"] > counts["input_tokens"]):
        return False
    steps, interpretations = [], []
    members = set(payload["members"])
    previous, solved, parent, searches = -1, False, None, 0
    for e in trace:
        i, stage = e["event_index"], e["stage"]
        if type(i) is not int or not previous <= i < len(events) or stage != "model" and "role" in e:
            return False
        if stage != "model":
            parent = e
        quantity = e.get("simulated_searches", 0)
        if type(quantity) is not int or quantity < 0 or quantity and stage not in ("worker", "simulation"):
            return False
        searches += quantity
        if i != previous and events[i][0] == "return":
            members = set(events[i][1]["members"])
        previous = i
        if stage == "api":
            steps.append((i, e["action"], e["actor"]))
            rejected = i >= 0 and events[i][0] in ("old-sign", "outsider")
            if not row.get("error") and not (400 <= e["status"] < 500 if rejected else 200 <= e["status"] < 300):
                return False
            if e["action"] == "leave":
                members.discard(e["actor"])
        elif stage == "simulation":
            steps.append((i, stage, e["action"]))
        elif stage == "checkpoint":
            steps.append((i, stage, e["fields"]))
        elif stage == "worker":
            if i < 0 or events[i][0] != "run":
                return False
            solved |= e["action"] == "solve"
        elif stage == "model":
            if type(e["elapsed_ms"]) is not int or not 0 <= e["elapsed_ms"] <= counts["elapsed_ms"] + 1:
                return False
            if e.get("error"):
                if not row.get("error"):
                    return False
                continue
            if e["role"] == "interpret":
                if (parent is None or parent["stage"] != "api" or parent["action"] != "interpret"
                        or parent["actor"] != e["actor"] or parent["event_index"] != i):
                    return False
                interpretations.append((i, e["actor"]))
                if (not re.fullmatch("[a-f0-9]{32}", e["salt"])
                        or any(not re.fullmatch("[a-f0-9]{64}", e[k]) for k in ("raw_hard", "checked_hard"))):
                    return False
            elif e["role"] == "decision":
                if not _decision_valid(e, members):
                    return False
                if e["matched"] and (parent is None or parent["stage"] != "worker" or parent["action"] != "solve"
                                     or parent["event_index"] != i or parent.get("scope_revision") != e["revision"]):
                    return False
            elif e["role"] != "plan":
                return False
        else:
            return False
    # 失败记录可以中途停止；要求失败也跑到所有检查点反而会让真实超时消失。
    if searches != counts["simulated_searches"]:
        return False
    return bool(row.get("error")) or (
        first is not None and searches > 0 and solved and any(e["role"] == "decision" for e in calls)
        and counts["completed_events"] == len(events) and steps == list(_required_steps(payload))
        and interpretations == list(dict(_briefs(payload))))


def require_frozen(item, row, version):
    issues = profile_issues(row)
    if row.get("mode") not in ("MODEL", "RUNNER_ERROR"):
        issues.append("MISSING_SOURCE")
    if issues or (version is not None and version != row["cli"]):
        raise ValueError(f"不满足冻结的模型、CLI 或工作流版本要求: {item['id']} {issues}")
    cap = item["task"]["budget"]
    if type(row.get("timeout")) is not int or not 0 < row["timeout"] <= cap["seconds"]:
        raise ValueError(f"模型时限缺失或超出预算: {item['id']}")
    if row.get("mode") == "RUNNER_ERROR":
        return  # 有完整来源的运行器异常仍须作为失败保留。
    counts = row
    if item["suite"] == "e2e":
        counts = row["metrics"]
        try:
            valid = _story_valid(item, row)
        except (KeyError, TypeError, IndexError):
            valid = False
        if not valid:
            raise ValueError(f"故事轨迹与计数不符: {item['id']}")
    elif row.get("model_calls") != 1 or type(row.get("model_calls")) is not int:
        raise ValueError(f"单轮模型调用次数不符: {item['id']}")
    # 超时通常略超过墙钟预算，必须保留原始超时记录；超预算的成功不能认定为达标。
    if not row.get("error") and not within_budget(item, counts):
        raise ValueError(f"成功记录超过任务预算: {item['id']}")


def _links(events, entries):
    """回复必须位于同一议题、改车之后或本人答复陪同之前。"""
    proposals = [(i, e[1]) for i, e in enumerate(events) if e[0] == "choose"]
    requests = [(i, e[2], e[1]) for i, e in enumerate(events) if e[0] == "answer"]

    def linked(e, i, sender, target, action):
        j = e.get("event_index")
        if type(j) is not int or not 0 <= j < len(events) or events[j][0] != "run":
            return False
        if any(step[0] == "return" for step in events[min(i, j):max(i, j)]):
            return False
        if action == "ASK_COMMITMENT" and e.get("round") == 2 and (
                not e.get("recipient") or e.get("requested_target") != target):
            return False
        return ((j > i if action == "COUNTER" else j < i) and e.get("action") == action
                and e.get("actor") != target and (not sender or sender == e.get("actor"))
                and target in e.get("targets", []))

    result = {}
    if len({actor for _, actor in proposals}) == 1:
        result["COUNTER"] = all(any(linked(e, i, None, actor, "COUNTER") for e in entries)
                                for i, actor in proposals)
    if requests:
        result["ASK_COMMITMENT"] = all(any(linked(e, i, b, p, "ASK_COMMITMENT") for e in entries)
                                       for i, b, p in requests)
    return result


def goal_evidence(item, report):
    """动作命中不代表原始字段全对；程序修正、他人同意和系统完成也不代表模型达标。"""
    result = dict(model_action_met=None, model_goal_met=None, **mandate_evidence(item, report))
    if report["mode"] != "MODEL":
        return dict(result, goal_evidence="NO_MODEL_TRACE")
    events = item["input"]["events"]
    entries = [e for e in report.get("trace", []) if e.get("stage") == "model" and e.get("role") == "decision"]
    eligible = [e for e in entries if e.get("matched") and e.get("actor") and not e.get("error")
                and e.get("action") == e.get("checked_action") and e.get("source") in ("MODEL", "CORRECTED")
                and e.get("option") and e["option"] == e.get("checked_option")]
    linked = _links(events, eligible)
    exact = _links(events, [e for e in eligible if e["source"] == "MODEL" and not e.get("corrected_fields")
                           and all(k in e and e[k] == e.get("checked_" + k) for k in ("basis", "wait_minutes"))])
    result.update(required_actions=sorted(linked), matched_actions=sorted(k for k, v in linked.items() if v))
    if not linked:
        return dict(result, goal_evidence="NO_ATTRIBUTABLE_ACTION")
    if not entries:
        return dict(result, goal_evidence="NO_DECISION_TRACE")
    if not linked.keys() <= {e.get("action") for e in entries if not e.get("error")}:
        return dict(result, model_action_met=False, model_goal_met=False, goal_evidence="NO_RAW_ACTION")
    if not all("event_index" in e and "matched" in e for e in entries):
        return dict(result, goal_evidence="LEGACY_TRACE")
    result.update(model_action_met=all(linked.values()), model_goal_met=False)
    if not result["model_action_met"]:
        return dict(result, goal_evidence="ACTION_NOT_MATCHED")
    if not all(exact.values()):
        return dict(result, goal_evidence="DECISION_CORRECTED")
    if result["raw_mandates_ok"] is None:
        return dict(result, model_goal_met=None, goal_evidence="NO_MANDATE_EVIDENCE")
    if not result["raw_mandates_ok"] or not result["system_mandates_ok"]:
        return dict(result, goal_evidence="MANDATE_MISMATCH")
    if (report.get("error") or not within_budget(item, report["metrics"])
            or any(e.get("error") for e in report["trace"] if e.get("stage") == "model")
            or report["observed"] not in item["expect"].get("any_of", [item["expect"]])):
        return dict(result, goal_evidence="STORY_NOT_COMPLETED")
    return dict(result, model_goal_met=True, goal_evidence="RAW_DECISION_MATCHED")
