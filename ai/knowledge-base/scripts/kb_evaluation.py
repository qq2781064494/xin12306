"""Compare single-pass and expanded retrieval on checked-in customer questions."""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path
from statistics import median
from time import perf_counter

from kb_corpus import CORPUS_FORMAT
from kb_core import load, sha, write
from kb_customer_search import RESULT_LIMIT

CASES = Path("retrieval/evaluation-cases.json")


def evidence_targets(cases: list[dict], records: dict) -> dict[str, list[set[str]]]:
    """Resolve human-readable article labels against the selected release."""
    labels = {record["article"]: key for key, record in records.items() if "article" in record}
    targets = {}
    for case in cases:
        case_id = case["id"]
        if case_id in targets:
            raise ValueError(f"Duplicate evaluation case: {case_id}")
        groups = [{labels.get(label, label) for label in group} for group in case.get("evidence", [])]
        if any(not group or group - records.keys() for group in groups):
            raise ValueError(f"Missing evaluation evidence in this release: {case_id}")
        targets[case_id] = groups
    return targets


def score_case(case: dict, groups: list[set[str]], result: dict, elapsed: float) -> dict:
    """Check evidence completeness separately from the chosen conversational action."""
    cited = [citation["evidence_id"] for citation in result["citations"][:RESULT_LIMIT]]
    ids = set(cited)
    missing = min((group - ids for group in groups), key=lambda group: (len(group), sorted(group)), default=set())
    route_ok = (
        result["action"] == case["expected_action"]
        and ("missing_context" not in case or sorted(result["missing_context"]) == sorted(case["missing_context"]))
        and ("expected_tool" not in case or result.get("tool_request") == case["expected_tool"])
    )
    scoring_trace = [*result["trace"], *result.get("failed_judge_trace", [])]
    model_requests = sum(
        len(step.get("scoring", {}).get("decisions", [])) + bool(step.get("error"))
        for step in scoring_trace if step.get("scoring", {}).get("backend") == "omlx"
    )
    return {
        "evidence_complete": not missing if groups else None, "missing_ids": sorted(missing),
        "route_ok": route_ok, "actual_action": result["action"], "actual_tool": result.get("tool_request"),
        "actual_missing_context": result["missing_context"], "stop_reason": result["stop_reason"],
        "cited_ids": cited, "hops": sum(row["hop"] > 0 and bool(row["candidates"]) for row in result["trace"]),
        "bridges": [{"id": cite["evidence_id"], "parent": cite["parent"], "term": cite["bridge_term"]}
                    for cite in result["citations"] if cite["via"] == "keyword"],
        "elapsed_ms": round(elapsed, 4),
        "requested_judge": result.get("requested_judge", "rules"),
        "effective_judge": result.get("effective_judge", "rules"),
        "degraded": result.get("degraded", False),
        "degradation_reason": result.get("degradation_reason"),
        "scoring_applied": result.get("scoring_applied", False),
        "judgments": result.get("judgments", 0),
        "initial_candidate_ids": [hit["id"] for hit in result["trace"][0]["candidates"]] if result["trace"] else [],
        "raw_bm25_candidate_ids": result.get(
            "raw_bm25_candidate_ids",
            [hit["id"] for hit in result["trace"][0]["candidates"]] if result["trace"] else [],
        ),
        "retrieval_stop_reason": result.get("retrieval_stop_reason", result["stop_reason"]),
        "retrieval_version": result.get("retrieval_version"), "stop_policy": result.get("stop_policy"),
        "model_requests": model_requests,
        "model_score_ms": sum(step.get("scoring", {}).get("score_ms", 0) for step in scoring_trace
                              if step.get("scoring", {}).get("backend") == "omlx"),
        "answer_completeness": result.get("answer_completeness"),
        "reused_judgments": result.get("reused_judgments", 0),
    }


def summarize(results):
    """Use the same denominators and nearest-rank P95 for all modes."""
    rows = list(results)
    durations = sorted(row["elapsed_ms"] for row in rows)
    expected_evidence = [row for row in rows if row["evidence_complete"] is not None]
    return {
        "questions": len(rows), "evidence_questions": len(expected_evidence),
        "complete_at_5": sum(row["evidence_complete"] for row in expected_evidence),
        "actions_correct": sum(row["route_ok"] for row in rows),
        "p95_ms": durations[math.ceil(0.95 * len(rows)) - 1],
        "degraded_queries": sum(row.get("degraded", False) for row in rows),
        "model_scored_queries": sum(row.get("effective_judge") == "jev" and row.get("scoring_applied", False)
                                   and not row.get("degraded", False) for row in rows),
        "judgments": sum(row.get("judgments", 0) for row in rows),
        "mean_ms": sum(durations) / len(durations),
        "median_ms": median(durations),
        "total_ms": sum(durations),
        "model_requests": sum(row.get("model_requests", 0) for row in rows),
        "model_score_ms": sum(row.get("model_score_ms", 0) for row in rows),
        "reused_judgments": sum(row.get("reused_judgments", 0) for row in rows),
    }


def render(report: dict) -> str:
    """Keep aggregate comparisons and concrete failures readable in the local report."""
    comparison = report["comparison"]

    def counts(summary, key, total):
        denominator = summary[total]
        return f"{summary[key]}/{denominator}" if denominator else "—"

    lines = [
        "# 12306 检索 MVP 对照报告", "", f"发布版本 `{report['release_id']}`。",
        f"数据快照日期为 {report['as_of']}，政策业务审核待完成。",
        "", f"三组使用同一版本、相同初查候选上限 {report['candidate_k']}、最多返回 {RESULT_LIMIT} 个来源记录。",
        "条号组最多跟随两轮同版引用。关键词组在首轮找不到可跟随的引用时，尝试用原文关键词补查。",
        "题目为本项目另行编写的回归场景。P95 为单进程预热后单次查询耗时，不含加载和校验发布包的时间。",
        f"本次加载和校验发布包耗时 {report['open_ms']:.1f} ms。",
        "", "| 场景 | 单轮完整证据 | 条号组完整证据 | 关键词组完整证据 | 关键词组动作及追问 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for group, modes in {"合计": comparison, **report["by_group"]}.items():
        before, references, after = modes["single"], modes["references"], modes["expanded"]
        lines.append(
            f"| {group} | {counts(before, 'complete_at_5', 'evidence_questions')} "
            f"| {counts(references, 'complete_at_5', 'evidence_questions')} "
            f"| {counts(after, 'complete_at_5', 'evidence_questions')} "
            f"| {counts(after, 'actions_correct', 'questions')} |"
        )
    lines.extend([
        "", f"单轮 P95 为 {comparison['single']['p95_ms']:.2f} ms，条号组为 "
        f"{comparison['references']['p95_ms']:.2f} ms，关键词组为 {comparison['expanded']['p95_ms']:.2f} ms。",
        "", "## 条号引用补齐的题目", "",
    ])
    improved = [row for row in report["cases"] if row["single"]["evidence_complete"] is False
                and row["references"]["evidence_complete"] is True]
    for row in improved:
        lines.append(f"- `{row['id']}` {row['question']}")
    if not improved:
        lines.append("本轮没有靠条号引用新增完整证据的题目。")
    lines.extend(["", "## 关键词补齐的题目", ""])
    keyword_gains = [row for row in report["cases"] if row["references"]["evidence_complete"] is False
                     and row["expanded"]["evidence_complete"] is True]
    for row in keyword_gains:
        phrases = "、".join(bridge["term"] for bridge in row["expanded"]["bridges"])
        lines.append(f"- `{row['id']}` {row['question']} 使用原文词“{phrases}”补查。")
    if not keyword_gains:
        lines.append("本轮没有靠关键词新增完整证据的题目。")
    lines.extend(["", "## 多跳后仍需修复的题目", ""])
    failures = [row for row in report["cases"] if row["expanded"]["evidence_complete"] is False
                or not row["expanded"]["route_ok"]]
    for row in failures:
        outcome = row["expanded"]
        details = [f"缺 `{'`, `'.join(outcome['missing_ids'])}`"] if outcome["missing_ids"] else []
        if not outcome["route_ok"]:
            details.append(f"期望动作 `{row['expected_action']}`，实际 `{outcome['actual_action']}`，"
                           f"追问 `{outcome['actual_missing_context']}`，工具 `{outcome['actual_tool']}`")
        lines.append(f"- `{row['id']}` {row['question']} {'。'.join(details)}。")
    if not failures:
        lines.append("本轮回归场景全部通过。")
    lines.extend(["", "每题引用、跳数和耗时见同目录 `latest-demo.json`。", ""])
    return "\n".join(lines)


def evaluate(root: Path, open_search, release_id=None, *, candidate_k=20, judge="rules", cases_path=None,
             progress=None, stop_policy="converged", experiment_dir=None) -> dict:
    """Run all modes against the same reader and rotate their execution order."""
    if judge == "jev":
        return evaluate_jev(root, open_search, release_id, candidate_k=candidate_k,
                            cases_path=cases_path, progress=progress, stop_policy=stop_policy,
                            experiment_dir=experiment_dir)
    if judge != "rules" or cases_path is not None:
        raise ValueError("Custom cases are supported with --judge jev")
    cases_path = root / CASES
    cases = load(cases_path)
    if not cases or not 1 <= candidate_k <= 100:
        raise ValueError("Missing evaluation cases or invalid candidate budget")
    started = perf_counter()
    reader = open_search(root, "demo", release_id)
    open_ms = (perf_counter() - started) * 1000
    try:
        if reader.bundle.get("format") != CORPUS_FORMAT:
            raise ValueError("Publish the full customer demo before evaluation")
        targets = evidence_targets(cases, reader.bundle["records"])
        options = {
            "single": {"max_hops": 0, "expand_keywords": False},
            "references": {"max_hops": 2, "expand_keywords": False},
            "expanded": {"max_hops": 2, "expand_keywords": True},
        }
        for question in ("晚点联程票怎么退", "上海虹桥的电报码"):
            reader.ask(question, candidate_k=candidate_k)
        rows = []
        for position, case in enumerate(cases):
            row = dict(case)
            modes = list(options)
            offset = position % len(modes)
            modes = modes[offset:] + modes[:offset]
            for mode in modes:
                started = perf_counter()
                result = reader.ask(case["question"], context=case.get("context"), as_of=case.get("as_of"),
                                    candidate_k=candidate_k, **options[mode])
                elapsed = (perf_counter() - started) * 1000
                row[mode] = score_case(case, targets[case["id"]], result, elapsed)
            rows.append(row)
        actual_id, as_of = reader.manifest["release_id"], reader.bundle["as_of"]
    finally:
        reader.close()

    comparisons = {mode: summarize(row[mode] for row in rows) for mode in options}
    groups = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
    report = {
        "release_id": actual_id, "as_of": as_of, "candidate_k": candidate_k, "open_ms": round(open_ms, 4),
        "case_sha256": sha(cases_path.read_bytes()), "comparison": comparisons, "cases": rows,
        "by_group": {group: {mode: summarize(row[mode] for row in subset) for mode in options}
                     for group, subset in groups.items()},
    }
    target = root / "runtime/reports/latest-demo.json"
    write(target, report)
    markdown = target.with_suffix(".md")
    markdown.write_text(render(report), encoding="utf-8")
    return {"release_id": actual_id, "comparison": comparisons, "report": str(markdown), "json_report": str(target)}


def render_jev(report: dict) -> str:
    """Separate end-to-end quality, the common-loop control and visible degradation."""
    lines = [
        "# SAG2 本地 JEV 检索对照", "",
        f"发布版本：`{report['release_id']}`；语料快照：{report['as_of']}。",
        f"模型：`{report['model']}`；提示版本：`{report['prompt_version']}`。",
        f"评测集：`{report['cases_file']}`；SHA256：`{report['case_sha256']}`。",
        "", "原算法作为既有基线和失败回退。SAG2 算法控制组与 JEV 组采用相同检索循环和预算，"
        "扩展种子由各自评分决定。来源元数据范围约束在候选截断与模型评分前应用，不增加题型白名单。",
        "每轮最多 20 次判断，最多两轮补查，最多返回五条证据。"
        "完全相同的查询内模型输入可复用，变化的上下文重新评分；检索停止不声明答案完整。",
        "题目预期依据不进入检索、提示或索引。分数表示证据用途判断，来源仍为待业务审核的演示快照。",
        "完整度只核对预先标注的来源组，不代表生成答复正确率，也未穷尽所有可能的等价引文。",
        f"P95 统计每题 ask 用时，包含检索和模型调用，不含发布包加载校验；本次发布包加载共 {report['open_ms']:.1f} ms。",
        "", "| 方式 | 必要证据完整@5 | 动作及追问正确 | 实际模型评分题数 | 降级题数 | P95 耗时 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    labels = {"algorithm": "原算法", "sag2_rules": "SAG2 算法控制", "jev": "SAG2 JEV"}
    for mode, summary in report["comparison"].items():
        lines.append(
            f"| {labels[mode]} | {summary['complete_at_5']}/{summary['evidence_questions']} "
            f"| {summary['actions_correct']}/{summary['questions']} | {summary['model_scored_queries']} "
            f"| {summary['degraded_queries']} | {summary['p95_ms']:.1f} ms |"
        )
    lines.extend([
        "", f"BM25 候选一致：`{report.get('raw_bm25_candidates_equal')}`；"
        f"实际首轮候选一致：`{report['initial_candidates_equal']}`。"
        "实际候选差异须与每题的检索约束一起核对。",
        f"检索实现：`{report.get('retrieval_version')}`；停止策略：`{report.get('stop_policy')}`。",
        f"单独记录的模型预热：`{report.get('warmup', {})}`。",
        "证据完整率统计有标注依据的全部题目，包含降级查询；实际 JEV 成功评分和降级返回分别记录，"
        "站点精确查询与实时信息分流不计为模型评分。",
        f"实际 JEV 请求 {report['comparison']['jev']['model_requests']} 次，"
        f"查询内复用 {report['comparison']['jev']['reused_judgments']} 次。",
        "", "## JEV 回退记录", "",
    ])
    failures = [row for row in report["cases"] if row["jev"]["degraded"]]
    for row in failures:
        lines.append(f"- `{row['id']}`：`{row['jev']['degradation_reason']}`。")
    if not failures:
        lines.append("本轮没有发生评分服务降级。")
    lines.extend(["", "## JEV 证据或动作未通过的题目", ""])
    misses = [row for row in report["cases"] if row["jev"]["evidence_complete"] is False or not row["jev"]["route_ok"]]
    for row in misses:
        lines.append(
            f"- `{row['id']}` {row['question']} 缺少：`{row['jev']['missing_ids']}`；"
            f"动作：`{row['jev']['actual_action']}`；"
            f"追问：`{row['jev']['actual_missing_context']}`。"
        )
    if not misses:
        lines.append("本轮全部通过；这些结果只覆盖此处冻结的评测题。")
    child = next((row for row in report["cases"] if row["id"] == "keyword-01"), None)
    if child:
        lines.extend(["", "## 儿童单独占座的实际过程", "", child["question"], ""])
        for mode in labels:
            outcome = child[mode]
            lines.append(f"### {labels[mode]}")
            lines.append("")
            for step in outcome["trace"]:
                scored = step.get("judgments", [])
                scoring = (
                    f"逐条判断 {len(scored)} 条" if "judgments" in step
                    else f"算法检查 {len(step['keyword_scoring']['candidates'])} 条补查候选"
                    if "keyword_scoring" in step else "BM25 排序"
                )
                lines.append(f"- 第 {step['hop']} 轮：新候选 {len(step['candidates'])} 条；{scoring}。")
                for hit in sorted(scored, key=lambda item: -item["evidence_score"])[:5]:
                    lines.append(
                        f"- 候选 `{hit['id']}`：本轮分 {hit['round_score']:.4f}，"
                        f"保留分 {hit['evidence_score']:.4f}，判断 `{hit['decision']}`。"
                    )
                for query in step.get("keyword_queries", []):
                    lines.append(f"- 从 `{query['parent']}` 提取“{query['term']}”，命中 {query['candidates']} 条。")
            lines.append("")
            for citation in outcome["citations"]:
                lines.append(f"- `{citation['evidence_id']}`：{citation['title']}。")
            lines.append("")
    lines.extend(["完整候选、每轮判断、引用原文、扩展词及模型错误见同名 JSON 报告。", ""])
    return "\n".join(lines)


def evaluate_jev(root: Path, open_search, release_id=None, *, candidate_k=20, cases_path=None,
                 progress=None, stop_policy="converged", experiment_dir=None) -> dict:
    """Measure legacy rules and the same SAG2 loop with algorithm or real JEV scoring."""
    from kb_jev import PROMPT_VERSION
    from kb_sag2 import RETRIEVAL_VERSION
    from kb_core import now

    path = Path(cases_path) if cases_path is not None else root / CASES
    cases = load(path)
    if not isinstance(cases, list) or not cases or not 1 <= candidate_k <= 100:
        raise ValueError("Missing evaluation cases or invalid candidate budget")
    readers, rows = {}, []
    started = perf_counter()
    warmup, checkpoint = {}, None
    suffix = "holdout" if "holdout" in path.stem else "regression"
    # Freeze the implementation before measuring; a mid-run code change invalidates a comparison.
    implementation_paths = [root / "kb.py", *(root / "scripts" / name for name in (
        "kb_sag2.py", "kb_customer_search.py", "kb_keywords.py", "kb_lexical.py", "kb_evaluation.py",
    ))]
    implementation = {str(file.relative_to(root)): sha(file.read_bytes()) for file in implementation_paths}
    try:
        for mode, scorer in (("algorithm", "rules"), ("sag2_rules", "sag2-rules"), ("jev", "jev")):
            reader = open_search(root, "demo", release_id, judge=scorer)
            readers[mode] = reader
            release_id = reader.manifest["release_id"]
        source = readers["algorithm"]
        if experiment_dir is not None:
            experiment_dir = Path(experiment_dir).resolve()
            if not experiment_dir.is_relative_to(root.resolve()):
                raise ValueError("Experiment reports must stay inside the knowledge workspace")
            archived = experiment_dir / "after" / f"latest-jev-{suffix}.json"
            checkpoint = experiment_dir / "after/checkpoints" / suffix
            if archived.exists() or checkpoint.exists():
                raise ValueError("Use a new experiment: an existing report or checkpoint must not be overwritten")
            manifest = load(experiment_dir / "before/manifest.json")
            adapter_hash = sha((root / "scripts/kb_jev.py").read_bytes())
            if (readers["jev"].evidence_judge.config.model != manifest["model"]
                    or PROMPT_VERSION != manifest["prompt_version"]
                    or adapter_hash != manifest["files"]["scripts/kb_jev.py"]
                    or release_id != manifest["release_id"]):
                raise ValueError("Model, prompt adapter or release differs from the frozen baseline")
            baseline_cases = load(experiment_dir / "before/runtime/reports" /
                                  ("latest-jev-holdout.json" if "holdout" in path.stem else "latest-jev-regression.json"))
            if sha(path.read_bytes()) != baseline_cases["case_sha256"]:
                raise ValueError("Evaluation questions differ from the frozen baseline")
            checkpoint.mkdir(parents=True, exist_ok=False)
            write(checkpoint / "status.json", {
                "state": "running", "started_at": now(), "total": len(cases), "completed": 0,
                "model": readers["jev"].evidence_judge.config.model, "prompt_version": PROMPT_VERSION,
                "case_sha256": sha(path.read_bytes()), "implementation_sha256": implementation,
            })
        targets = evidence_targets(cases, source.bundle["records"])
        open_ms = (perf_counter() - started) * 1000
        # Warm one real source independently; its time and requests are excluded from benchmark rows.
        warm_id = next(key for key, record in source.records.items() if record["record_type"] == "official_faq")
        warm_started = perf_counter()
        try:
            _, warm_details = readers["jev"].evidence_judge.score(
                "请判断候选原文是否提供铁路业务规定。", [{"id": warm_id}], source.records, [],
            )
            warmup = {"elapsed_ms": (perf_counter() - warm_started) * 1000,
                      "requests": 1, "model": warm_details["model"], "success": True}
        except RuntimeError as error:
            warmup = {"elapsed_ms": (perf_counter() - warm_started) * 1000,
                      "requests": 1, "success": False, "error": str(error)}
        for position, case in enumerate(cases):
            row = dict(case)
            modes = list(readers)
            offset = position % len(modes)
            for mode in modes[offset:] + modes[:offset]:
                started = perf_counter()
                result = readers[mode].ask(
                    case["question"], context=case.get("context"), as_of=case.get("as_of"),
                    candidate_k=candidate_k, max_hops=2, stop_policy=stop_policy,
                )
                row[mode] = {
                    **score_case(case, targets[case["id"]], result, (perf_counter() - started) * 1000),
                    "trace": result["trace"], "citations": result["citations"],
                    "retrieval_stop_reason": result.get("retrieval_stop_reason"),
                    "failed_judge_trace": result.get("failed_judge_trace", []),
                    "retrieval_constraints": result.get("retrieval_constraints"),
                }
            rows.append(row)
            if checkpoint is not None:
                # Per-case files preserve actual observations even if a later model request is interrupted.
                write(checkpoint / f"{case['id']}.json", row)
                status = load(checkpoint / "status.json")
                write(checkpoint / "status.json", {
                    **status, "updated_at": now(), "completed": len(rows), "last_case": case["id"],
                })
            if progress:
                progress(position + 1, len(cases), case["id"], row["jev"])
        model = readers["jev"].evidence_judge.config.model
        as_of = source.bundle["as_of"]
    finally:
        for reader in readers.values():
            reader.close()
    if any(sha(file.read_bytes()) != implementation[str(file.relative_to(root))]
           for file in implementation_paths):
        raise ValueError("Implementation changed during evaluation; checkpoint data remains for audit")
    comparisons = {mode: summarize(row[mode] for row in rows) for mode in readers}
    initial_equal = all(
        row["algorithm"]["initial_candidate_ids"] == row["sag2_rules"]["initial_candidate_ids"]
        == row["jev"]["initial_candidate_ids"] for row in rows
    )
    raw_equal = all(
        row["algorithm"]["raw_bm25_candidate_ids"] == row["sag2_rules"]["raw_bm25_candidate_ids"]
        == row["jev"]["raw_bm25_candidate_ids"] for row in rows
    )
    report = {
        "release_id": release_id, "as_of": as_of, "model": model, "prompt_version": PROMPT_VERSION,
        "candidate_k": candidate_k, "open_ms": round(open_ms, 4), "cases_file": str(path),
        "case_sha256": sha(path.read_bytes()), "comparison": comparisons,
        "initial_candidates_equal": initial_equal, "raw_bm25_candidates_equal": raw_equal, "cases": rows,
        "retrieval_version": RETRIEVAL_VERSION, "stop_policy": stop_policy,
        "created_at": now(), "warmup": warmup,
        "adapter_sha256": sha((root / "scripts/kb_jev.py").read_bytes()),
        "implementation_sha256": implementation,
    }
    target = root / f"runtime/reports/latest-jev-{suffix}.json"
    write(target, report)
    markdown = target.with_suffix(".md")
    markdown.write_text(render_jev(report), encoding="utf-8")
    if experiment_dir is not None:
        write(archived, report)
        archived.with_suffix(".md").write_text(render_jev(report), encoding="utf-8")
        write(checkpoint / "status.json", {
            **load(checkpoint / "status.json"), "state": "complete", "completed_at": now(),
        })
    return {
        "release_id": release_id, "comparison": comparisons, "initial_candidates_equal": initial_equal,
        "raw_bm25_candidates_equal": raw_equal, "report": str(markdown), "json_report": str(target),
        "experiment_report": str(archived) if experiment_dir is not None else None,
    }
