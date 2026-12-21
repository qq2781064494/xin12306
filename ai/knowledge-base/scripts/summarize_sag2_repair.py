"""Compare immutable real-model runs without feeding evaluation labels back into retrieval."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from kb_core import ROOT, load, now, sha, write
from kb_evaluation import evidence_targets, summarize
from kb_jev import EVIDENCE_QUESTION, HEADER
from record_sag2_repair import experiment, verify_inputs

MODES = {"algorithm": "原算法", "sag2_rules": "SAG2 算法控制", "jev": "BF16 JEV"}


def normalized_result(result):
    """Derive request counts from old raw traces using the same definitions as the new reports."""
    trace = [*result["trace"], *result.get("failed_judge_trace", [])]
    scores = [step.get("scoring", {}) for step in trace if step.get("scoring", {}).get("backend") == "omlx"]
    return {
        **result,
        "model_requests": sum(len(row.get("decisions", [])) for row in scores)
        + sum(bool(step.get("error")) for step in trace if step.get("scoring", {}).get("backend") == "omlx"),
        "model_score_ms": sum(row.get("score_ms", 0) for row in scores),
        "reused_judgments": sum(len(step.get("scoring", {}).get("reused_score_ids", [])) for step in trace),
    }


def source_observations(result, groups, records):
    """Locate missing evidence after the run, without inventing scores for unjudged passages."""
    cited = set(result["cited_ids"])
    required = min(groups, key=lambda group: (len(group - cited), sorted(group)), default=set())
    rounds = [step for step in result["trace"] if "judgments" in step]
    final = rounds[-1]["judgments"] if rounds else []
    ordered = sorted(final, key=lambda hit: (-hit["evidence_score"], -hit.get("fusion_score", 0), hit["id"]))
    rank = {hit["id"]: position + 1 for position, hit in enumerate(ordered)}
    observations = []
    for key in sorted(required):
        scores = [{"hop": step["hop"], "score": hit["evidence_score"],
                   "round_score": hit["round_score"], "decision": hit.get("decision")}
                  for step in rounds for hit in step["judgments"] if hit["id"] == key]
        observations.append({
            "id": key, "title": records[key]["title"], "selected": key in cited,
            "scored": bool(scores), "scores": scores, "final_score_rank": rank.get(key),
            "location": (
                "selected" if key in cited else "scored_but_absent_final_pool" if scores and key not in rank
                else "scored_but_not_selected" if scores else "not_scored"
            ),
        })
    return observations


def transition(before, after):
    """Keep routing changes and evidence changes separate."""
    old, new = before["evidence_complete"], after["evidence_complete"]
    return "improved" if old is False and new is True else "regressed" if old is True and new is False else "unchanged"


def compact(result):
    """Keep both selected sources and cost available in every per-question diff."""
    keys = ("evidence_complete", "missing_ids", "route_ok", "actual_action", "actual_missing_context",
            "cited_ids", "elapsed_ms", "model_requests", "judgments", "hops", "retrieval_stop_reason",
            "degraded", "effective_judge", "reused_judgments")
    return {**{key: result.get(key) for key in keys},
            "retrieval_stop_reason": result.get("retrieval_stop_reason") or result.get("stop_reason")}


def cost_profile(report, records):
    """Reconstruct prompt character sizes offline; these are not tokens or measured cache misses."""
    lengths = []
    for row in report["cases"]:
        for step in row["jev"]["trace"]:
            if step.get("scoring", {}).get("backend") != "omlx":
                continue
            for decision in step["scoring"].get("decisions", []):
                key = decision["id"]
                state = json.dumps({
                    "original_question": row["question"], "user_context": row.get("context") or {},
                    "retained_evidence": [
                        {"id": item, "title": records[item]["title"], "text": records[item]["text"]}
                        for item in step["context_evidence_ids"] if item != key
                    ],
                }, ensure_ascii=False)
                criterion = json.dumps({
                    "question": EVIDENCE_QUESTION, "candidate_id": key,
                    "candidate_title": records[key]["title"], "candidate_passage": records[key]["text"],
                }, ensure_ascii=False)
                prompt = f"{HEADER}[State]\n{state}\n\n[Question]\n{criterion}\n\n[Options]\nA. yes\nB. no\n\nAnswer:"
                lengths.append(len(prompt))
    rows = [normalized_result(row["jev"]) for row in report["cases"]]
    elapsed = sum(row["elapsed_ms"] for row in rows)
    score_ms = sum(row["model_score_ms"] for row in rows)
    requests = sum(row["model_requests"] for row in rows)
    return {
        "model_score_ms": score_ms, "ask_ms": elapsed,
        "model_scoring_fraction": score_ms / elapsed if elapsed else 0,
        "mean_scoring_ms_per_request": score_ms / requests if requests else 0,
        "reconstructed_successful_prompt_count": len(lengths),
        "mean_prompt_chars": sum(lengths) / len(lengths) if lengths else 0,
        "max_prompt_chars": max(lengths, default=0), "total_prompt_chars": sum(lengths),
        "limitation": "Character counts reconstructed from frozen prompt v3; no measured token/cache telemetry.",
    }


def trace_invariants(report):
    """Check method invariants against real traces independently of expected answers or evidence IDs."""
    queries, rounds, reused, requests = 0, 0, 0, 0
    for case in report["cases"]:
        result = case["jev"]
        if result.get("degraded") or not result.get("scoring_applied"):
            continue
        queries += 1
        logical = 0
        for step in result["trace"]:
            pool = set(step["pool_ids"])
            judged = step["judgments"]
            assert step["original_question"] == case["question"], case["id"]
            assert pool == {hit["id"] for hit in judged} and len(pool) == len(judged), case["id"]
            assert len(pool) <= 20, case["id"]
            assert all(hit["round_score"] == hit["evidence_score"] and hit["decision"] == "ranked"
                       for hit in judged), case["id"]
            if step["hop"]:
                mandatory = set(step["protected_bm25_ids"]) | set(step["carried_seed_ids"])
                union = mandatory | {hit["id"] for hit in step["candidates"]}
                assert mandatory <= pool <= union, case["id"]
            score = step["scoring"]
            fresh = len(score.get("decisions", []))
            cached = len(score.get("reused_score_ids", []))
            assert fresh + cached == len(pool), case["id"]
            logical += len(pool)
            rounds += 1
            requests += fresh
            reused += cached
        assert logical == result["judgments"] and logical <= 60, case["id"]
        assert len(result["trace"]) <= 3 and len(result["cited_ids"]) <= 5, case["id"]
    return {"successful_model_queries": queries, "model_rounds": rounds,
            "actual_model_requests": requests, "reused_scores": reused, "passed": True}


def source_coverage(report, records):
    """Separate first recall, all scored sources, the final pool and actual citations after the run."""
    targets = evidence_targets(report["cases"], records)
    counts = Counter()
    missing_after_scoring, selection_losses, selection_gains = [], [], []
    for case in report["cases"]:
        result, groups = case["jev"], targets[case["id"]]
        if not groups or not result.get("scoring_applied") or result.get("degraded"):
            continue
        rounds = [step for step in result["trace"] if "judgments" in step]
        raw_rank = sorted(rounds[-1]["judgments"],
                          key=lambda hit: (-hit["evidence_score"], -hit.get("fusion_score", 0), hit["id"]))
        counts["model_scored_evidence_questions"] += 1
        stages = {
            "initial_candidates": {hit["id"] for hit in rounds[0]["candidates"]},
            "all_scored": {hit["id"] for step in rounds for hit in step["judgments"]},
            "final_pool": {hit["id"] for hit in rounds[-1]["judgments"]},
            "raw_final_top5": {hit["id"] for hit in raw_rank[:5]},
            "final_citations": set(result["cited_ids"]),
        }
        complete = {stage: any(group <= ids for group in groups) for stage, ids in stages.items()}
        counts.update({stage: int(value) for stage, value in complete.items()})
        if complete["all_scored"] and not complete["final_citations"]:
            missing_after_scoring.append(case["id"])
        if complete["raw_final_top5"] and not complete["final_citations"]:
            selection_losses.append(case["id"])
        if not complete["raw_final_top5"] and complete["final_citations"]:
            selection_gains.append(case["id"])
    return {**dict(counts), "all_required_scored_but_not_cited": missing_after_scoring,
            "raw_top5_complete_but_not_cited": selection_losses,
            "selection_recovers_incomplete_raw_top5": selection_gains}


def compare_split(target, suffix, manifest, records):
    """Reject changed questions, release, prompt or model before building a before/after table."""
    paths = {
        "before": target / f"before/runtime/reports/latest-jev-{suffix}.json",
        "after": target / f"after/latest-jev-{suffix}.json",
    }
    reports = {label: load(path) for label, path in paths.items()}
    old, new = reports["before"], reports["after"]
    for key in ("model", "prompt_version", "release_id", "case_sha256", "candidate_k"):
        if old[key] != new[key]:
            raise ValueError(f"Comparison input changed: {suffix}/{key}")
    if new["adapter_sha256"] != manifest["files"]["scripts/kb_jev.py"]:
        raise ValueError("The adapter must be unchanged throughout this comparison")
    if [row["id"] for row in old["cases"]] != [row["id"] for row in new["cases"]]:
        raise ValueError("Questions must stay in the same order")
    targets = evidence_targets(new["cases"], records)
    summary = {label: {mode: summarize(normalized_result(row[mode]) for row in report["cases"])
                       for mode in MODES} for label, report in reports.items()}
    for mode, row in summary["before"].items():
        # Added cost columns must not silently alter the original quality or P95 definitions.
        for key in ("complete_at_5", "actions_correct", "questions", "p95_ms", "judgments"):
            if row[key] != old["comparison"][mode][key]:
                raise ValueError(f"Historical metric could not be reproduced: {suffix}/{mode}/{key}")
    rows = []
    for before, after in zip(old["cases"], new["cases"]):
        if before["question"] != after["question"]:
            raise ValueError("Question text changed")
        old_jev, new_jev = normalized_result(before["jev"]), normalized_result(after["jev"])
        rows.append({
            "id": before["id"], "question": before["question"],
            "evidence_transition": transition(old_jev, new_jev),
            "route_transition": (
                "improved" if not old_jev["route_ok"] and new_jev["route_ok"]
                else "regressed" if old_jev["route_ok"] and not new_jev["route_ok"] else "unchanged"
            ),
            "before": compact(old_jev), "after": compact(new_jev),
            "source_observations": {
                label: source_observations(row["jev"], targets[row["id"]], records)
                for label, row in (("before", before), ("after", after))
            },
        })
    return {
        "reports": {key: str(value.relative_to(ROOT)) for key, value in paths.items()},
        "report_sha256": {key: sha(value.read_bytes()) for key, value in paths.items()},
        "summary": summary, "cases": rows,
        "evidence_changes": {
            kind: [row["id"] for row in rows if row["evidence_transition"] == kind]
            for kind in ("improved", "regressed")
        },
        "route_changes": {
            kind: [row["id"] for row in rows if row["route_transition"] == kind]
            for kind in ("improved", "regressed")
        },
        "stop_counts": {
            label: dict(Counter(row["jev"].get("retrieval_stop_reason") or row["jev"]["stop_reason"]
                                for row in report["cases"]))
            for label, report in reports.items()
        },
        "initial_candidates_equal": new["initial_candidates_equal"],
        "raw_bm25_candidates_equal": new["raw_bm25_candidates_equal"],
        "after_judgment_histogram": dict(Counter(str(row["jev"]["judgments"]) for row in new["cases"])),
        "cost_profile": {label: cost_profile(report, records) for label, report in reports.items()},
        "trace_invariants": trace_invariants(new),
        "source_coverage": {label: source_coverage(report, records) for label, report in reports.items()},
    }


def metric_table(splits):
    """Show all three methods, including controls that did not improve."""
    lines = [
        "| 题集 | 阶段 | 方式 | 证据完整@5 | 动作/追问 | P50 | P95 | 平均 | 总耗时 | 模型请求 | 逻辑判断 |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for suffix, split in splits.items():
        for stage, methods in split["summary"].items():
            for mode, row in methods.items():
                lines.append(
                    f"| {'回归' if suffix == 'regression' else '口语'} {row['questions']} 题 "
                    f"| {'修复前' if stage == 'before' else '修复后'} | {MODES[mode]} "
                    f"| {row['complete_at_5']}/{row['evidence_questions']} "
                    f"| {row['actions_correct']}/{row['questions']} "
                    f"| {row['median_ms'] / 1000:.3f}s | {row['p95_ms'] / 1000:.3f}s "
                    f"| {row['mean_ms'] / 1000:.3f}s | {row['total_ms'] / 1000:.2f}s "
                    f"| {row['model_requests']} | {row['judgments']} |"
                )
    return lines


def render(report):
    """Record every question's changes and the observed location of each missing source."""
    total = sum(split["summary"]["after"]["jev"]["questions"] for split in report["splits"].values())
    evidence_total = sum(split["summary"]["after"]["jev"]["evidence_questions"] for split in report["splits"].values())
    lines = [
        "# SAG2 通用检索修复：真实模型前后对照", "",
        f"记录时间：{report['created_at']}；实验：`{report['run_id']}`。",
        f"模型：`{report['model']}`；提示：`{report['prompt_version']}`；来源：`{report['release_id']}`。",
        "", "模型权重、提示适配器、题集及来源均锁定。题目标签只用于运行后的来源核对，"
        f"不参与召回、排序或停止。{total} 题中只有 {evidence_total} 题带证据标注；完整度不是生成答案正确率。",
        "旧评分重放与撤回的题型特例不计入本报告。两次真实运行时间不同、服务器缓存状态未重置，"
        "耗时为观察值，不声称严格冷缓存加速。", "",
        *metric_table(report["splits"]),
    ]
    for suffix, split in report["splits"].items():
        lines.extend([
            "", f"## {'回归题' if suffix == 'regression' else '口语复测题'}", "",
            f"证据改善：`{split['evidence_changes']['improved']}`；"
            f"证据退步：`{split['evidence_changes']['regressed']}`。",
            f"动作改善：`{split['route_changes']['improved']}`；"
            f"动作退步：`{split['route_changes']['regressed']}`。",
            f"首轮候选相同：`{split['initial_candidates_equal']}`；"
            f"原始 BM25 候选相同：`{split['raw_bm25_candidates_equal']}`。",
            f"修复前停止原因：`{split['stop_counts']['before']}`。",
            f"修复后停止原因：`{split['stop_counts']['after']}`。", "",
            f"不读取答案的真实轨迹检查：`{split['trace_invariants']}`。", "",
            f"只统计实际模型评分且有标注的政策题，来源阶段完整度：`{split['source_coverage']}`。"
            "阶段完整度仅作事后定位，不参与实际检索。", "",
            "模型耗时剖面（字符数按固定提示格式离线重建，不是 token 或实际缓存未命中量）：", "",
            "| 阶段 | 模型评分占 ask 耗时 | 平均每个请求 | 平均输入字符 | 最大输入字符 |",
            "| --- | ---: | ---: | ---: | ---: |",
        ])
        for stage, cost in split["cost_profile"].items():
            lines.append(
                f"| {stage} | {cost['model_scoring_fraction']:.2%} "
                f"| {cost['mean_scoring_ms_per_request']:.1f} ms "
                f"| {cost['mean_prompt_chars']:.0f} | {cost['max_prompt_chars']} |"
            )
        lines.extend([
            "",
            "| 题目 | 证据前→后 | 动作前→后 | 秒前→后 | 请求前→后 | 修复后缺失证据 |",
            "| --- | --- | --- | ---: | ---: | --- |",
        ])
        for row in split["cases"]:
            old, new = row["before"], row["after"]
            show = lambda value: "通过" if value is True else "未通过" if value is False else "无标注"
            lines.append(
                f"| `{row['id']}` {row['question'].replace('|', '／')} "
                f"| {show(old['evidence_complete'])}→{show(new['evidence_complete'])} "
                f"| {show(old['route_ok'])}→{show(new['route_ok'])} "
                f"| {old['elapsed_ms'] / 1000:.3f}→{new['elapsed_ms'] / 1000:.3f} "
                f"| {old['model_requests']}→{new['model_requests']} | `{new['missing_ids']}` |"
            )
        lines.extend(["", "### 失分及变化题的来源位置", ""])
        for row in split["cases"]:
            if (row["after"]["evidence_complete"] is not False
                    and row["evidence_transition"] == "unchanged"
                    and row["after"]["route_ok"]):
                continue
            lines.extend(["", f"#### {row['id']}", "", row["question"], ""])
            for stage in ("before", "after"):
                lines.append(f"- {stage}：引用 `{row[stage]['cited_ids']}`；"
                             f"缺失 `{row[stage]['missing_ids']}`；停止 `{row[stage]['retrieval_stop_reason']}`。")
                for observation in row["source_observations"][stage]:
                    if observation["selected"]:
                        continue
                    lines.append(
                        f"- {stage} 未引用 `{observation['id']}`（{observation['title']}）："
                        f"`{observation['location']}`；最终原始分数名次 "
                        f"`{observation['final_score_rank']}`；各轮分数 `{observation['scores']}`。"
                    )
    lines.extend([
        "", "这些位置诊断只描述已观察到的流程；没有单项消融时，不能把收益或退步都归因于某一个改动。"
        "未评分来源与已评分但未选中的来源分开记录，不能把所有失分都归为 BM25 召回或模型失败。",
        "完整逐轮候选、分数、来源引文与检查点保存在各实验原始 JSON 报告中。", "",
    ])
    return "\n".join(lines)


def main():
    """Write a new comparison only after both complete real-model reports exist."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default="sag2-repair-20261212-03")
    args = parser.parse_args()
    manifest = verify_inputs(args.run_id)
    target = experiment(args.run_id)
    output = target / "comparison.json"
    if output.exists():
        raise ValueError("Comparison records are immutable; use a new experiment")
    records = load(ROOT / "runtime/releases" / manifest["release_id"] / "bundle.json")["records"]
    report = {
        "created_at": now(), "run_id": args.run_id, "model": manifest["model"],
        "prompt_version": manifest["prompt_version"], "release_id": manifest["release_id"],
        "analysis_script_sha256": sha(Path(__file__).read_bytes()),
        "splits": {suffix: compare_split(target, suffix, manifest, records)
                   for suffix in ("regression", "holdout")},
    }
    write(output, report)
    output.with_suffix(".md").write_text(render(report), encoding="utf-8")
    print(str(output.with_suffix(".md")))


if __name__ == "__main__":
    main()
