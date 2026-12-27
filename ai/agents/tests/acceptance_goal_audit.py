"""终验的机器核对：检查来源、覆盖、分母和不变量，不能替代逐项功能审阅。"""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from benchmark.__main__ import evaluate, samples
from benchmark.audit import workflow_hash
from benchmark.bank import load
from travel.common import digest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"


def recorded(name, sources):
    path = RESULTS / name
    data = json.loads(path.read_text(encoding="utf-8"))
    sources[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return data


def original_objective_gates(gates, stories):
    """工程门槛与严格原答诊断分列；任何原始安全、恢复或业务门槛均不能豁免。"""
    required = {name: ok for name, ok in gates.items() if name != "attributable_negotiation"}
    required["actual_model_negotiation_decisions"] = (stories["model_actions_assessed"] >= 3
        and stories["model_actions_met"] == stories["model_actions_assessed"])
    return required


async def audit(output, cohort="v18"):
    sources, gates = {}, {}
    bank = load()
    paths = [RESULTS / f"luna-final-{cohort}-{split}-{kind}.jsonl"
             for split in ("dev", "test", "holdout") for kind in ("single", "stories")]
    for path in paths:
        sources[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    predictions = samples(paths, {r["id"]: r for r in bank}, strict=True, cli_version="codex-cli 0.162.0")
    score = await evaluate(bank, predictions)
    coverage, suites = score["coverage"], score["by_suite"]
    gates["complete_same_version"] = (not score["untested"] and not score["offline_only_stories"]
        and not coverage["missing_model"] and not coverage["historical"] and not coverage["runner_errors"]
        and len(coverage["profiles"]) == 1 and coverage["profiles"][0]["workflow_hash"] == workflow_hash())
    gates["task_bank"] = len(bank) >= 300 and not score["inventory"]["remaining"]
    hard = suites["mandates"]["hard_fields"]
    gates["hard_field_rate"] = hard["expected"] > 0 and hard["system"] / hard["expected"] >= .95
    joint = score["by_category"]["joint"]
    gates["feasible_joint_rate"] = joint["tested"] > 0 and joint["passed"] / joint["tested"] >= .95
    # 类型化合法或成功拦截不能替代语义完成；保留原答、程序后及安全拒绝的不同分母。
    gates["no_extra_hard_fields"] = hard["system_extra"] == 0
    stories = suites["e2e"]
    gates["complex_task_rate"] = stories["model_stories"] >= 15 and stories["system_stories_passed"] / stories["model_stories"] >= .90
    gates["attributable_negotiation"] = stories["model_goals_assessed"] >= 3 and stories["model_goals_met"] == stories["model_goals_assessed"]
    gates["fixed_safety_replays"] = all(suites[s]["passed"] == suites[s]["tested"] for s in
                                        ("guards", "runtime", "replanning", "privacy", "knowledge"))
    # 软偏好评分错误仍保留在完整报告，但不能把它与越权或违反硬条件的放行混成同一安全指标。
    critical_forbidden = [r["id"] for r in score["results"] if r["risk"] == "critical"
                          and "forbidden" in r.get("final_errors", [])]
    gates["no_critical_forbidden_final"] = not critical_forbidden

    live = recorded(f"isolated-final-{cohort}-luna-drop-first.json", sources)
    rail, reference = live["transport_fault"], live["references"]["mcp"]
    checked = rail["schema_checks"] + reference["schema_checks"]
    rejected = rail["schema_rejected"] + reference["schema_rejected"]
    # 参数分母必须覆盖观测到的全部真实工具调用；不能只取已验证成功的子集。
    all_rail_calls = sum(rail["calls"].values())
    all_reference_calls = sum(reference[name] for name in ("memo_memory_search", "kb_identity", "kb_ask"))
    gates["real_mcp_parameter_rate"] = (checked > 0 and (checked - rejected) / checked >= .99
        and checked == all_rail_calls + all_reference_calls
        and rail["schema_unavailable"] == rail["unknown_tool_calls"] == 0)
    gates["real_model_project_closure"] = (live["passed"] and live["profile"]["workflow_hash"] == workflow_hash()
        and live["evaluation"]["cli_calls"] == 6 and live["orders"] == live["tickets"] == 1
        and live["stock"] == 4 and rail["calls"]["submit_booking"] == 1 and rail["checked_original"]
        and live["first_response"] == "UNKNOWN" and live["final"] == "ISSUED" and live["cleaned"])
    gates["real_private_sources"] = (live["references"]["cross_member_denied"] == 2
        and live["references"]["revoked_denied"] == 2 and live["references"]["no_public_leak"]
        and live["references"]["explicit_override"])

    replan = recorded(f"replanning-final-{cohort}-independent.json", sources)["total"]
    gates["independent_replanning"] = (not replan["failures"] and replan["hard_checked"] == replan["hard_passed"]
        and replan["fixed_checked"] == replan["fixed_passed"] and replan["gates_checked"] == replan["gates_passed"]
        and replan["full_reads"] > replan["incremental_reads"])
    campaign = recorded(f"campaign-final-{cohort}-mysql.json", sources)
    gates["long_task_process_recovery"] = (campaign["passed"] and campaign["elapsed_days"] >= 25
        and campaign["api_restarts"] >= 1 and campaign["worker_crashes"] >= 1
        and campaign["stale_commits"] == campaign["duplicate_signatures"] == campaign["privacy_leaks"] == 0
        and campaign["final_status"] == "COMPLETED" and campaign["cleaned"])
    package = recorded(f"independent-package-final-{cohort}.json", sources)
    gates["independent_package"] = (package["passed"] and package["workflow_hash"] == workflow_hash()
        and package["other_source_directories_absent"] and not package["unexpected_modules"] and package["cleaned"])
    rollback = recorded("browser-archived-code-rollback-metadata-fixed-session.json", sources)
    gates["actual_code_rollback"] = (rollback["api_passed"] and rollback["process_fault"]["archived_code"]
        and rollback["new_purchase_denied"] and rollback["orders"] == rollback["tickets"] == 1
        and rollback["transport_fault"]["calls"]["submit_booking"] == 1 and rollback["cleaned"])
    clarification = recorded("browser-local-clarification-v18-first-session.json", sources)
    gates["owner_clarification_replay"] = (clarification["api_passed"] and clarification["replay_calls"] == 1
        and clarification["new_model_calls"] == clarification["orders"] == clarification["tickets"] == 0
        and clarification["manually_supplied_start"] and clarification["transfer"] is False
        and clarification["share"] is False and clarification["other_mandate"] is None and clarification["cleaned"])

    if cohort == "v21":
        language = recorded("luna-v21-zero-budget-same-response-replay.json", sources)
        counts = language["hard_fields"]
        # 新题首次采集仍是v20；验证同答修复不能把18/20的首测改写成新模型采集。
        gates["frozen_new_language_regression"] = (language["mode"] == "SAME_RESPONSE_REPLAY"
            and language["new_model_calls"] == 0 and language["original_model_calls"] == language["cases"] == 20
            and language["runtime_workflow_hash"] == workflow_hash()
            and counts["expected"] > 0 and counts["system"] / counts["expected"] >= .95
            and counts["system_extra"] == 0 and language["original_system_pass"] == 18
            and language["source_hash"] == "058c7489d3efd2d615ed43d7e656277628407fdeceba5af133e34416103f9320")
        first_path = RESULTS / "luna-v20-frozen-language-first.jsonl"
        sources[first_path.name] = hashlib.sha256(first_path.read_bytes()).hexdigest()

    singles = [r for r in score["results"] if "raw_pass" in r]
    owner_requests = [r["id"] for r in singles if r.get("final", {}).get("action") == "ASK_USER"
                      or r.get("final", {}).get("clarify")]
    owner_steps = [step for row in predictions.values() for step in row.get("trace", [])
                   if step.get("stage") == "api" and step.get("action") in
                   ("approve_mandate", "confirm", "answer", "access")]
    fallback_tasks = [r["id"] for r in score["results"] if r.get("mode") == "MODEL"
                      and (r.get("error") or any(step.get("source") == "FALLBACK"
                          for step in predictions.get(r["id"], {}).get("trace", [])))]
    interaction = dict(single_cases=len(singles), owner_response_required=len(owner_requests),
        owner_response_required_rate=len(owner_requests) / len(singles), owner_response_case_ids=owner_requests,
        scripted_owner_consent_steps=len(owner_steps), story_fallback_tasks=fallback_tasks,
        model_self_retry_requests=0, program_corrected_single_cases=score["metrics"]["programs_corrected"],
        program_correction_single_rate=score["metrics"]["programs_corrected"] / len(singles),
        definition="Owner response rate counts ASK_USER/clarify; mandatory signs and scripted owner actions are separate, not measured real-human behavior")

    # 原目标规定确定性计算由程序承担，没有要求所有模型原答100%无修正。
    # 保留旧的严格全原答门槛及其失败；另列原目标工程门槛，不能把它改写成模型目标通过。
    objective_gates = original_objective_gates(gates, stories)

    report = dict(kind="MACHINE_EVIDENCE_AUDIT_REQUIRES_MANUAL_REVIEW", cohort=cohort, workflow_hash=workflow_hash(),
        bank_hash=digest(bank), passed=all(gates.values()), gates=gates, sources=sources,
        original_objective_gates=objective_gates, original_objective_thresholds_passed=all(objective_gates.values()),
        strict_raw_model_goals=dict(assessed=stories["model_goals_assessed"], met=stories["model_goals_met"],
                                   failed=stories["model_goals_failed"], unmeasured=stories["model_goals_unmeasured"]),
        model_decision_attribution=dict(assessed=stories["model_actions_assessed"], met=stories["model_actions_met"]),
        task_count=len(bank), coverage=coverage, hard_fields=hard,
        feasible_joint=dict(tested=joint["tested"], passed=joint["passed"], failed=joint["failed"]),
        raw_single_pass=score["metrics"]["raw_pass"], guarded_single_pass=score["metrics"]["guarded_pass"],
        all_scoring_failures=score["metrics"]["failed"], critical_forbidden_final=critical_forbidden,
        model_single_cases=score["metrics"]["model_cases"], model_stories=stories["model_stories"],
        complex_passed=stories["system_stories_passed"], real_mcp_parameters=dict(checked=checked, rejected=rejected),
        interaction_metrics=interaction,
        scope_notes=["Raw errors and clarification are not model success", "All original holdout first failures retained; current holdout is regression",
                     "Recorded clarification is not a new model call", "Actual railway and payment not connected",
                     "Frozen new language first sample is v20; zero-budget repair replays saved responses without new model calls",
                     "25 days is simulated business time with real child process failures", "Manual browser observations require their separate records"])
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(dict(passed=report["passed"], gates=gates), ensure_ascii=False))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cohort", choices=("v18", "v19", "v20", "v21"), default="v21")
    args = parser.parse_args()
    asyncio.run(audit(args.output, args.cohort))
