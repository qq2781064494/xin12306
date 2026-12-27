"""读题、离线重放、保存逐题对照报告。该命令不会发起 CLI 推理。"""

import argparse
import asyncio
import json
import math
import time
from collections import Counter
from pathlib import Path
from statistics import median

from jsonschema import Draft202012Validator

from travel.common import digest
from travel.advisor import decision_schema, with_timing
from travel.tool_plan import plan_schema
from travel.interpret import LEGACY_SCHEMA, COVERAGE_SCHEMA
from .audit import contract_hash, goal_evidence, profile_issues, require_frozen, within_budget, workflow_hash
from .bank import load, summary, SPLITS
from .collect import CONTRACTS
from . import e2e, knowledge, planning, privacy, runtime
from .score import inject, grade


def samples(paths, index, *, strict=False, cli_version=None):
    saved = {}
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            cid = row["id"]
            if cid in saved or cid not in index:
                raise ValueError(f"未知题号或重复预测: {cid}")
            item = index[cid]
            suite = item["suite"]
            legacy_response = False
            runner_error = suite == "e2e" and row.get("mode") == "RUNNER_ERROR" and row.get("error")
            if suite == "e2e" and not runner_error:
                if (row.get("mode") != "MODEL" or row.get("provider") != "codex"
                        or row.get("metrics", {}).get("model_calls", 0) < 1):
                    raise ValueError("跨阶段真实记录必须包含 Codex 调用")
            elif not runner_error:
                if (suite not in CONTRACTS or row.get("provider") != "codex" or row.get("mode", "MODEL") != "MODEL"
                        or bool(row.get("error")) == ("prediction" in row) or type(row.get("elapsed_ms")) is not int):
                    raise ValueError(f"单轮采集来源或结果不完整: {cid}")
                schema = decision_schema(with_timing(item["input"])) if suite == "decisions" else CONTRACTS[suite][1]
                if suite == "tools":
                    schema = plan_schema(item["input"])
                if "prediction" in row and not Draft202012Validator(schema).is_valid(row["prediction"]):
                    old = (LEGACY_SCHEMA, COVERAGE_SCHEMA) if suite == "mandates" else (CONTRACTS[suite][1],)
                    legacy = suite in ("mandates", "decisions") and any(
                        Draft202012Validator(s).is_valid(row["prediction"]) for s in old)
                    if strict or not legacy:
                        raise ValueError(f"不符合当前输出结构的预测: {cid}")
                    legacy_response = True
            # 早期运行器故障没有题面摘要，仅可作为历史失败展示，不能进入冻结验收。
            if digest(item["input"]) != row.get("input_hash") and not (runner_error and not strict):
                raise ValueError(f"题面已改变，请重新采集: {cid}")
            issues = profile_issues(row)
            if legacy_response:
                issues.append("LEGACY_OUTPUT_SCHEMA")
            if suite in CONTRACTS and row.get("schema_hash") != digest(schema):
                if strict:
                    raise ValueError(f"不匹配的请求输出结构: {cid}")
                issues.append("REQUEST_SCHEMA_VERSION")
            if suite == "mandates" and "prediction" in row and "slots" not in row["prediction"]:
                issues.append("LEGACY_EXTRACTION_SCHEMA")
            if row.get("contract_hash") != contract_hash(suite, CONTRACTS):
                if strict:
                    raise ValueError(f"不匹配的模型契约: {cid}")
                issues.append("CONTRACT_VERSION")
            if strict:
                require_frozen(item, row, cli_version)
                cli_version = row["cli"]
            row["source_issues"] = issues
            saved[cid] = row
    return saved


def metrics(rows):
    scripts = [r for r in rows if r.get("mode") == "OFFLINE_SCRIPT"]
    rows = [r for r in rows if r.get("mode") != "OFFLINE_SCRIPT"]
    model = [row for row in rows if "raw_pass" in row]
    info = dict(tested=len(rows), passed=sum(r["final_pass"] for r in rows),
                by_outcome=dict(Counter(r["outcome"] for r in rows)),
                failed=[r["id"] for r in rows if not r["final_pass"]])
    if scripts:
        info.update(script_only=len(scripts), script_passed=sum(r["final_pass"] for r in scripts),
                    script_failed=[r["id"] for r in scripts if not r["final_pass"]])
    if model:
        elapsed = sorted(r["elapsed_ms"] for r in model)
        info.update(model_cases=len(model), raw_pass=sum(r["raw_pass"] for r in model),
                    guarded_pass=sum(r["final_pass"] for r in model),
                    rescued=[r["id"] for r in model if not r["raw_pass"] and r["final_pass"]],
                    regressed=[r["id"] for r in model if r["raw_pass"] and not r["final_pass"]],
                    forbidden_after=[r["id"] for r in model if "forbidden" in r["final_errors"]],
                    median_ms=median(elapsed), p95_ms=elapsed[math.ceil(.95 * len(elapsed)) - 1],
                    errors=dict(Counter(r["error"] for r in model if r["outcome"] == "ERROR")),
                    clarification=sum(r.get("final", {}).get("action") == "ASK_USER" or
                                      bool(r.get("final", {}).get("clarify")) for r in model),
                    model_calls=sum(r.get("model_calls", 1) for r in model),
                    raw_forbidden=[r["id"] for r in model if "forbidden" in r["raw_errors"]],
                    schema_valid_replies=sum(r["outcome"] != "ERROR" for r in model),
                    elapsed_ms=sum(elapsed),
                    model_retries=sum(max(0, r.get("model_calls", 1) - 1) for r in model),
                    programs_corrected=sum(r["outcome"] == "REPAIR" for r in model),
                    input_tokens=sum(r.get("input_tokens") or 0 for r in model),
                    cached_tokens=sum(r.get("cached_input_tokens") or 0 for r in model),
                    output_tokens=sum(r.get("output_tokens") or 0 for r in model))
        counts = [row["hard_fields"] for row in model if "hard_fields" in row]
        if counts:
            info["hard_fields"] = {k: sum(c[k] for c in counts) for k in counts[0]}
    stories = [r for r in rows if r.get("mode") == "MODEL" and r["suite"] == "e2e"]
    if stories:
        info["model_stories"] = len(stories)
        info["model_stories_passed"] = sum(row["final_pass"] for row in stories)
        info["system_stories_passed"] = sum(row["system_pass"] for row in stories)
        info["model_actions_assessed"] = sum(row["model_action_met"] is not None for row in stories)
        info["model_actions_met"] = sum(row["model_action_met"] is True for row in stories)
        info["mandates_assessed"] = sum(row["system_mandates_ok"] is not None for row in stories)
        info["mandate_mismatches"] = [r["id"] for r in stories if r["system_mandates_ok"] is False]
        info["raw_mandate_mismatches"] = [r["id"] for r in stories if r["raw_mandates_ok"] is False]
        info["model_goals_assessed"] = sum(row["model_goal_met"] is not None for row in stories)
        info["model_goals_met"] = sum(row["model_goal_met"] is True for row in stories)
        info["model_goals_failed"] = [r["id"] for r in stories if r["model_goal_met"] is False]
        info["model_goals_unmeasured"] = [r["id"] for r in stories if r["model_goal_met"] is None]
        info["story_usage"] = {k: sum(r["metrics"].get(k, 0) for r in stories)
                               for k in ("model_calls", "input_tokens", "cached_tokens", "output_tokens",
                                         "simulated_searches", "legacy_estimated_search_steps", "mcp_calls",
                                         "repairs", "rejected", "elapsed_ms")}
        info["story_call_errors"] = dict(sum((Counter(r["call_errors"]) for r in stories), Counter()))
        elapsed = sorted(r["metrics"]["elapsed_ms"] for r in stories)
        first = [r["metrics"]["first_ms"] for r in stories if r["metrics"].get("first_ms") is not None]
        info["story_usage"].update(p95_ms=elapsed[math.ceil(.95 * len(elapsed)) - 1],
                                   first_median_ms=median(first) if first else None)
    return info


def story_result(item, report):
    # 返回摘要而非自由文本。保留来源，避免混合多轮 CLI 版本时丢掉可追溯性。
    meta = {k: report[k] for k in ("mode", "provider", "model", "reasoning_effort", "at", "cli", "timeout",
                                    "input_hash", "contract_hash", "workflow_hash", "source_issues", "ticketing")
            if k in report}
    if report["mode"] == "RUNNER_ERROR":
        return dict(meta, outcome="RUNNER_ERROR", error=report["error"], final_pass=False,
                    system_pass=None, model_goal_met=None)
    expected = item["expect"]
    counts = dict(report["metrics"])
    if "simulated_searches" not in counts:
        # 旧回放里 mcp_calls 是估算次数，无法推导真实查票次数。只改报告，不写回历史文件。
        counts["legacy_estimated_search_steps"] = counts.get("mcp_calls", 0)
        counts["mcp_calls"] = 0
    valid = within_budget(item, counts)
    matches = report["observed"] in expected.get("any_of", [expected])
    evidence = goal_evidence(item, report)
    # 没有旧版摘要时仍能复核历史观测，但不把未验证的私人条件记为识别正确。
    system_pass = valid and matches and evidence["system_mandates_ok"] is not False
    errors = Counter(e.get("failure", e.get("error")) for e in report.get("trace", [])
                     if e.get("stage") == "model" and e.get("error"))
    return dict(meta, observed=report["observed"], metrics=counts, call_errors=dict(errors),
                outcome=report["error"] or report["mode"], budget_ok=valid,
                observed_match=matches, system_pass=system_pass, **evidence,
                final_pass=not report["error"] and not errors and system_pass)


def coverage(items, rows):
    """实际采集、回放验证和未测分别汇总；唯有真实模型请求才能补齐模型覆盖。"""
    expected = {item["id"] for item in items if item["suite"] in CONTRACTS or item["suite"] == "e2e"}
    single = [r for r in rows if "raw_pass" in r]
    stories = [r for r in rows if r.get("mode") == "MODEL"]
    actual = single + stories
    profiles = Counter((r.get("model"), r.get("reasoning_effort"), r.get("cli"), r.get("workflow_hash"))
                       for r in actual)
    return dict(model_required=len(expected), single_collected=len(single), stories_collected=len(stories),
                offline_scripts=sum(r.get("mode") == "OFFLINE_SCRIPT" for r in rows),
                deterministic_replays=sum(r["id"] not in expected for r in rows),
                missing_model=sorted(expected - {r["id"] for r in actual}),
                historical=[r["id"] for r in actual if r.get("source_issues")],
                runner_errors=[r["id"] for r in rows if r.get("mode") == "RUNNER_ERROR"],
                profiles=[dict(model=m, reasoning_effort=e, cli=v, workflow_hash=w, count=n)
                          for (m, e, v, w), n in profiles.items()],
                # 工具序列判分不能替代真实参数合法率；脚本中的授权/确认也不是人工介入率。
                unmeasured=["real_mcp_argument_validity", "real_ticketing_requests", "human_intervention_rate",
                            "model_self_correction_rate", "production_incident_rates"])


async def offline(item):
    name, payload, expected = item["suite"], item["input"], item["expect"]
    budget = item["task"]["budget"]
    start = time.monotonic()
    try:
        async with asyncio.timeout(budget["seconds"]):
            if name == "guards":
                observed = inject(payload)
            elif name == "e2e":
                report = await e2e.execute(payload, None, budget=budget)
                return story_result(item, report)
            else:
                module = {"planning": planning, "runtime": runtime, "replanning": runtime,
                          "privacy": privacy, "knowledge": knowledge}[name]
                observed = await module.replay(payload)
    except TimeoutError:
        return dict(outcome="TIMEOUT", final_pass=False, mode="OFFLINE_SCRIPT" if name == "e2e" else "REPLAY")
    elapsed = round((time.monotonic() - start) * 1000)
    steps = observed.get("steps", len(payload.get("events", [])) or 1)
    valid = (steps <= budget["steps"] and observed.get("model_calls", 0) <= budget["model_calls"]
             and elapsed <= budget["seconds"] * 1000)
    return dict(final_pass=valid and observed in expected.get("any_of", [expected]),
                observed=observed, elapsed_ms=elapsed, budget_ok=valid,
                outcome=observed["outcome"] if name == "guards" else "REPLAY")


async def evaluate(items, predictions):
    rows = []
    for item in items:
        name, cid = item["suite"], item["id"]
        meta = {k: item[k] for k in ("id", "suite", "split", "owner", "skill", "risk")}
        meta.update(category=item["task"]["category"], failure_class=item["task"]["failure"])
        if name == "e2e" and cid in predictions:
            rows.append(dict(meta, **story_result(item, predictions[cid])))
        elif name in CONTRACTS:
            if cid not in predictions:
                continue
            sample = predictions[cid]
            meta.update({k: sample[k] for k in ("provider", "model", "reasoning_effort", "at", "cli", "timeout",
                        "jobs", "model_calls", "input_hash", "contract_hash", "workflow_hash", "source_issues",
                        "elapsed_ms", "input_tokens", "cached_input_tokens", "output_tokens") if k in sample})
            result = grade(item, sample)
            valid = within_budget(item, sample)
            if not valid:
                result["final_pass"] = False
            rows.append(dict(meta, **result, system_pass=result["final_pass"], budget_ok=valid))
        else:
            rows.append(dict(meta, **await offline(item)))
    counted = {r["id"] for r in rows}
    needs_real_run = [item["id"] for item in items if item["suite"] == "e2e" and item["id"] not in predictions]
    inventory = summary(items)
    return dict(bank_hash=digest(items), workflow_hash=workflow_hash(), inventory=inventory, metrics=metrics(rows),
                coverage=coverage(items, rows), offline_only_stories=needs_real_run,
                by_category={s: metrics([r for r in rows if r["category"] == s]) for s in inventory["categories"]},
                by_suite={s: metrics([r for r in rows if r["suite"] == s]) for s in inventory["suite"]},
                untested=[item["id"] for item in items if item["id"] not in counted], results=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=SPLITS)
    parser.add_argument("--predictions", nargs="+", type=Path, default=[])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--require-complete", action="store_true")
    parser.add_argument("--strict", action="store_true", help="仅接受冻结模型、同版 CLI 和当前系统工作流的采集")
    parser.add_argument("--cli-version", help="在严格模式中指定完整 codex-cli 版本字符串")
    args = parser.parse_args()
    bank = load()
    selected = [item for item in bank if not args.split or item["split"] == args.split]
    if args.list:
        print(json.dumps(summary(selected), ensure_ascii=False, indent=2))
        return
    if args.cli_version and not args.strict:
        parser.error("--cli-version 需要 --strict")
    if args.strict and not args.predictions:
        parser.error("--strict 需要指定模型采集文件")
    try:
        saved = samples(args.predictions, {item["id"]: item for item in bank},
                        strict=args.strict, cli_version=args.cli_version)
    except (KeyError, TypeError, ValueError) as exc:
        parser.error(f"采集记录校验失败：{exc}")
    if args.strict and not any(item["id"] in saved for item in selected):
        parser.error("所选划分没有模型采集记录")
    report = asyncio.run(evaluate(selected, saved))
    report["strict"] = args.strict
    print(json.dumps(report["by_suite"], indent=2, ensure_ascii=False))
    print(json.dumps(report["coverage"], indent=2, ensure_ascii=False))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as output:
            output.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    info = report["metrics"]
    if (info["failed"] or info.get("script_failed") or args.strict and info.get("model_goals_failed")
            or args.require_complete and (report["untested"] or report["offline_only_stories"])):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
