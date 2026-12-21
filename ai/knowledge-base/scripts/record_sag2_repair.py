"""Preserve the original implementation and record a reproducible SAG2 repair experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from kb_core import ROOT, identifier, load, now, sha, write

DEFAULT_RUN = "sag2-repair-20261212-01"
CODE = [
    "kb.py", "scripts/kb_sag2.py", "scripts/kb_customer_search.py", "scripts/kb_keywords.py",
    "scripts/kb_jev.py", "scripts/kb_evaluation.py", "scripts/test_jev_sag2.py",
    "scripts/test_customer_search.py", "README.md", "retrieval/CONTEXT.md", "schemas/data-model.md",
    "AGENTS.md", "scripts/record_sag2_repair.py", "scripts/summarize_sag2_repair.py",
    "scripts/audit_jev_retrieval.py",
]
INPUTS = ["retrieval/evaluation-cases.json", "retrieval/evaluation-holdout.json", "references/lock.json"]


def experiment(run_id):
    """Keep every snapshot inside the knowledge workspace."""
    return ROOT / "runtime/experiments" / identifier(run_id)


def fork_generic(run_id, parent_run):
    """Keep the true old baseline while withdrawing the task-specific intermediate attempt."""
    parent, target = experiment(parent_run), experiment(run_id)
    if target.exists():
        raise ValueError("A new experiment must not overwrite an existing run")
    target.mkdir(parents=True, exist_ok=False)
    shutil.copytree(parent / "before", target / "before")
    shutil.copy2(parent / "model-lock.json", target / "model-lock.json")
    withdrawn = parent / "withdrawn-task-specific"
    withdrawn.mkdir(parents=True, exist_ok=False)
    # Preserve the rejected implementation and its tests before removing the live module.
    hashes = {}
    for name in ("kb_completion.py", "test_completion.py"):
        source = ROOT / "scripts" / name
        shutil.copy2(source, withdrawn / name)
        hashes[name] = sha(source.read_bytes())
    write(withdrawn / "status.json", {
        "recorded_at": now(), "status": "withdrawn",
        "reason": "User requires general retrieval changes as corpus and evaluation questions grow.",
        "withdrawn_changes": [
            "child-seat-and-identity-specific completion and preferred citations",
            "linked-refund-specific candidate whitelist and reference suppression",
            "hand-added task-related tokenizer words",
        ],
        "cancelled_evaluation": {
            "command": "kb.py evaluate --judge jev --stop-policy evidence",
            "completed_progress_rows": 30, "total_rows": 61, "exit_code": 130,
            "valid_final_benchmark": False,
            "note": "Interrupted before report creation; no per-case checkpoint existed in this attempt.",
        },
        "files": hashes,
        "prior_smoke_results": "smoke.json",
        "note": "Intermediate smoke speedups must not be reported as gains of the generic method.",
    })
    write(target / "lineage.json", {
        "created_at": now(), "run_id": run_id, "parent_run": parent_run,
        "baseline_copied_from": str(parent / "before"),
        "purpose": "Generic SAG2 repair without question-specific candidate or completion rules.",
    })
    print(json.dumps({"experiment": str(target), "baseline": str(parent / "before"),
                      "withdrawn_attempt": str(withdrawn)}, ensure_ascii=False))


def fork_budget_fix(run_id, parent_run):
    """Preserve partial generic-run observations and start a fresh run for the pool-budget correction."""
    parent, target = experiment(parent_run), experiment(run_id)
    if target.exists():
        raise ValueError("A new experiment must not overwrite an existing run")
    status_path = parent / "after/checkpoints/regression/status.json"
    status = load(status_path)
    if status["state"] != "running":
        raise ValueError("This command records an interrupted intermediate run")
    reason = "Third-round history was incorrectly padded beyond protected + carried + incoming pool size."
    write(status_path, {
        **status, "state": "cancelled", "cancelled_at": now(), "exit_code": 130,
        "reason": reason, "valid_final_benchmark": False,
    })
    target.mkdir(parents=True, exist_ok=False)
    shutil.copytree(parent / "before", target / "before")
    shutil.copy2(parent / "model-lock.json", target / "model-lock.json")
    write(target / "lineage.json", {
        "created_at": now(), "run_id": run_id, "parent_run": parent_run,
        "baseline_copied_from": str(parent / "before"),
        "purpose": "Correct the generic final-round pool budget without changing model, prompts or evaluation inputs.",
        "cancelled_parent": {"completed": status["completed"], "total": status["total"], "reason": reason},
    })
    print(json.dumps({"experiment": str(target), "cancelled_parent": parent_run,
                      "preserved_rows": status["completed"]}, ensure_ascii=False))


def archive(run_id):
    """Never overwrite an existing baseline or copy credentials into an experiment."""
    target = experiment(run_id)
    if (target / "before/manifest.json").exists():
        print(json.dumps({"baseline": str(target / "before"), "status": "already_archived"}))
        return
    destination = target / "before"
    destination.mkdir(parents=True, exist_ok=False)
    paths = [ROOT / name for name in CODE + INPUTS]
    paths.extend(ROOT / f"runtime/reports/latest-jev-{suffix}.{extension}"
                 for suffix in ("regression", "holdout") for extension in ("json", "md"))
    paths.append(ROOT / "runtime/reports/jev-audit/report.md")
    paths.append(ROOT / "runtime/reports/jev-audit/summary.json")
    hashes = {}
    for source in paths:
        relative = source.relative_to(ROOT)
        output = destination / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, output)
        hashes[str(relative)] = sha(output.read_bytes())
    baseline = load(ROOT / "runtime/reports/latest-jev-regression.json")
    holdout = load(ROOT / "runtime/reports/latest-jev-holdout.json")
    write(destination / "manifest.json", {
        "created_at": now(), "run_id": run_id, "model": baseline["model"],
        "prompt_version": baseline["prompt_version"], "release_id": baseline["release_id"],
        "regression_sha256": baseline["case_sha256"], "holdout_sha256": holdout["case_sha256"],
        "files": hashes, "baseline_kind": "real_omlx_end_to_end",
        "note": "The 48/51 diagnostic replay is not an end-to-end baseline.",
    })
    print(json.dumps({"baseline": str(destination), "files": len(hashes)}, ensure_ascii=False))


def verify_inputs(run_id):
    """Refuse to compare experiments with changed questions, model or prompt text."""
    before = experiment(run_id) / "before"
    manifest = load(before / "manifest.json")
    for name, fingerprint in manifest["files"].items():
        # Validate the archived files themselves, not only today's copies of the frozen inputs.
        if sha((before / name).read_bytes()) != fingerprint:
            raise ValueError(f"Archived baseline changed: {name}")
    for name in INPUTS:
        if sha((ROOT / name).read_bytes()) != manifest["files"][name]:
            raise ValueError(f"Frozen comparison input changed: {name}")
    # This round changes retrieval, not the model adapter's request template.
    import kb_jev

    if kb_jev.DEFAULT_MODEL != manifest["model"] or kb_jev.PROMPT_VERSION != manifest["prompt_version"]:
        raise ValueError("The model or prompt version differs from the archived baseline")
    if sha((ROOT / "scripts/kb_jev.py").read_bytes()) != manifest["files"]["scripts/kb_jev.py"]:
        raise ValueError("This experiment freezes the entire JEV adapter, not just its version label")
    return manifest


def snapshot(run_id, label):
    """Record each completed stage without discarding the original source snapshots."""
    identifier(label)
    manifest = verify_inputs(run_id)
    target = experiment(run_id) / label
    target.mkdir(parents=True, exist_ok=False)
    files = [ROOT / name for name in CODE if (ROOT / name).is_file()]
    files.extend(ROOT / name for name in ("scripts/kb_lexical.py", "scripts/kb_completion.py",
                                        "requirements-retrieval.txt") if (ROOT / name).is_file())
    hashes = {}
    for source in files:
        name = source.relative_to(ROOT)
        output = target / name
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, output)
        hashes[str(name)] = sha(output.read_bytes())
    write(target / "manifest.json", {
        "created_at": now(), "model": manifest["model"], "prompt_version": manifest["prompt_version"],
        "files": hashes, "release_id": manifest["release_id"],
    })
    print(json.dumps({"snapshot": str(target), "files": len(hashes)}, ensure_ascii=False))


def model_lock(run_id):
    """Fingerprint installed weights without duplicating gigabytes into the experiment."""
    from kb_jev import DEFAULT_MODEL

    model = Path.home() / ".omlx/models/chaoliangUNSW" / DEFAULT_MODEL
    paths = sorted(model.glob("*.safetensors"))
    paths.extend(model / name for name in ("config.json", "tokenizer_config.json", "model.safetensors.index.json")
                 if (model / name).is_file())
    if not paths:
        raise ValueError("The installed BF16 model files were not found")
    files = {}
    for path in paths:
        with path.open("rb") as handle:
            fingerprint = hashlib.file_digest(handle, "sha256").hexdigest()
        files[path.name] = {"bytes": path.stat().st_size, "sha256": fingerprint}
    record = {"model": DEFAULT_MODEL, "path": str(model), "files": files}
    target = experiment(run_id) / "model-lock.json"
    if target.exists():
        if load(target) != record:
            raise ValueError("Installed model files changed during the experiment")
    else:
        write(target, record)
    print(json.dumps({"model_lock": str(target), "files": len(files), "verified": True}))


def control(run_id):
    """Measure the aligned loop with algorithms before enabling evidence-based stopping."""
    import sys
    from time import perf_counter

    sys.path.insert(0, str(ROOT))
    from kb import open_search
    from kb_evaluation import evidence_targets, score_case, summarize

    verify_inputs(run_id)
    destination = experiment(run_id) / "stage1-aligned"
    if not (destination / "manifest.json").is_file():
        raise ValueError("Preserve the aligned source snapshot first")
    for suffix, filename in (("regression", "evaluation-cases.json"), ("holdout", "evaluation-holdout.json")):
        cases = load(ROOT / "retrieval" / filename)
        rows, readers = [], {}
        try:
            for name, judge in (("algorithm", "rules"), ("sag2_rules", "sag2-rules")):
                readers[name] = open_search(ROOT, "demo", judge=judge)
            targets = evidence_targets(cases, readers["algorithm"].records)
            for case in cases:
                row = {"id": case["id"], "question": case["question"]}
                for name, reader in readers.items():
                    started = perf_counter()
                    result = reader.ask(case["question"], context=case.get("context"), as_of=case.get("as_of"),
                                        stop_policy="budget")
                    row[name] = {**score_case(case, targets[case["id"]], result,
                                             (perf_counter() - started) * 1000), "trace": result["trace"]}
                rows.append(row)
        finally:
            for reader in readers.values():
                reader.close()
        report = {"stage": "candidate_retention_rescoring_filtering", "uses_model": False, "stop_policy": "budget",
                  "cases_sha256": sha((ROOT / "retrieval" / filename).read_bytes()), "cases": rows,
                  "comparison": {name: summarize(row[name] for row in rows) for name in readers}}
        write(destination / f"control-{suffix}.json", report)
        print(json.dumps({suffix: report["comparison"]}, ensure_ascii=False), flush=True)


def main():
    """Archive first, then verify or preserve individual repair stages."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["archive", "verify", "snapshot", "model-lock", "control",
                                          "fork-generic", "fork-budget-fix"])
    parser.add_argument("--run-id", default=DEFAULT_RUN)
    parser.add_argument("--parent-run", default=DEFAULT_RUN)
    parser.add_argument("--label")
    args = parser.parse_args()
    if args.command == "archive":
        archive(args.run_id)
    elif args.command == "fork-generic":
        fork_generic(args.run_id, args.parent_run)
    elif args.command == "fork-budget-fix":
        fork_budget_fix(args.run_id, args.parent_run)
    elif args.command == "verify":
        print(json.dumps(verify_inputs(args.run_id), ensure_ascii=False, indent=2))
    elif args.command == "model-lock":
        model_lock(args.run_id)
    elif args.command == "control":
        control(args.run_id)
    elif args.label:
        snapshot(args.run_id, args.label)
    else:
        raise ValueError("A stage snapshot needs --label")


if __name__ == "__main__":
    main()
