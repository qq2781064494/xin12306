#!/usr/bin/env python3
"""Run the local ICM workflow and source-backed algorithm or JEV retrieval."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from threading import Lock

SCRIPTS = Path(__file__).resolve().parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from kb_core import ROOT, load, write
from kb_access import AccessDenied
from kb_corpus import CORPUS_FORMAT
from kb_customer_search import CustomerCatalog, CustomerRetriever
from kb_document_icm import check_draft, prepare
from kb_document_search import publish_demo, search_documents, warm_search
from kb_document_runtime import signature
from kb_documents import library
from kb_evaluation import evaluate
from kb_jev import JevEvidenceJudge
from kb_retrieval import Retriever
from kb_sag2 import AlgorithmEvidenceJudge
from kb_workflow import Pipeline, load_release, release_directory, save_trace

# 只给一问一答的 demo 规则检索保留最近一份全量语料。公开的 open_search 仍返回独立可变会话。
_DEMO = None
_DEMO_LOCK = Lock()


def run_pipeline(root: Path, run_id=None, channel="demo", review=None, *, sample=False) -> dict:
    """Execute the four checked stages in sequence."""
    pipeline = Pipeline(root, run_id)
    stages = {
        "ingest": pipeline.ingest(sample=sample),
        "curate": pipeline.curate(),
        "validate": pipeline.validate(),
        "publish": pipeline.publish(channel, review),
    }
    return {"run_id": pipeline.run_id, "stages": stages}


def open_search(root: Path, channel="production", release_id=None, *, judge="rules"):
    """Open one frozen release for a single caller or a repeated-query evaluation."""
    bundle, manifest, directory = load_release(root, channel, release_id)
    if judge not in {"rules", "jev", "sag2-rules"}:
        raise ValueError(f"Unknown retrieval judge: {judge}")
    path = directory / "index.sqlite"
    if bundle.get("format") == CORPUS_FORMAT:
        scorer = JevEvidenceJudge() if judge == "jev" else AlgorithmEvidenceJudge() if judge == "sag2-rules" else None
        return CustomerRetriever(bundle, manifest, path, evidence_judge=scorer)
    if judge != "rules":
        raise ValueError("SAG2 evidence scoring requires a full customer-corpus release")
    return Retriever(bundle, manifest, path)


def _demo_search(root, release_id):
    """Keep validated corpus data, not answers. Every question owns its database connection."""
    global _DEMO
    folder = release_directory(root, "demo", release_id).absolute()
    with _DEMO_LOCK:
        if _DEMO:
            previous, paths, stamp, catalog = _DEMO
            if previous == folder and signature(paths, follow_symlinks=False) == stamp:
                return CustomerRetriever(catalog.bundle, catalog.manifest, folder / "index.sqlite", catalog=catalog)

        # 只跟踪标准发布结构中的清单、原文、索引及父目录；旧包或符号链接继续逐次完整校验。
        sources = folder / "sources"
        paths = (folder, sources, folder / "manifest.json", folder / "bundle.json", folder / "index.sqlite")
        if sources.is_dir() and not sources.is_symlink():
            paths += tuple(sources.iterdir())
        before = signature(paths, follow_symlinks=False)
        bundle, manifest, _ = load_release(root, "demo", folder.name)
        if bundle.get("format") != CORPUS_FORMAT:
            return Retriever(bundle, manifest, folder / "index.sqlite")
        catalog = CustomerCatalog(bundle, manifest)
        names = {str(path.relative_to(folder)) for path in paths}
        if before != signature(paths, follow_symlinks=False):
            raise ValueError("Release changed while loading")
        hashes = manifest["file_sha256"].keys()
        if ({"bundle.json", "index.sqlite"} <= hashes <= names
                and all(s.get("release_file") in hashes for s in bundle["sources"])
                and not any(p.is_symlink() for p in paths)):
            _DEMO = (folder, paths, before, catalog)
        return CustomerRetriever(bundle, manifest, folder / "index.sqlite", catalog=catalog)


def query(root: Path, question: str, *, channel="production", release_id=None,
          context=None, task=None, as_of=None, candidate_k=20, max_hops=2, save=False, judge="rules",
          stop_policy="converged", space=None, category=None):
    """Open and close one immutable release around a query."""
    if space is not None:
        # Explicit space selection routes to the document catalog, never to a ticket-specific adapter.
        if channel != "demo" or judge != "rules" or task or as_of or context:
            raise ValueError("Document spaces currently support demo lexical search without task or date overrides")
        with library(root, space) as store:
            result = search_documents(store, question, category=category, release_id=release_id,
                                      candidate_k=candidate_k, max_hops=max_hops, stop_policy=stop_policy)
        if save:
            result["trace_path"] = str(save_trace(root, result))
        return result
    if category is not None:
        raise ValueError("A category filter requires a document space")
    retriever = (_demo_search(root, release_id) if channel == "demo" and judge == "rules"
                 else open_search(root, channel, release_id, judge=judge))
    try:
        options = {"context": context, "contract_id": task, "as_of": as_of,
                   "candidate_k": candidate_k, "max_hops": max_hops}
        if isinstance(retriever, CustomerRetriever):
            options["stop_policy"] = stop_policy
        result = retriever.ask(question, **options)
    finally:
        retriever.close()
    if save:
        result["trace_path"] = str(save_trace(root, result))
    return result


def search(question: str, *, context=None, root=ROOT, channel="production", release_id=None,
           as_of=None, max_hops=2, judge="rules", stop_policy="converged", space=None, category=None) -> dict:
    """Offer the same one-call evidence response to a future Agent tool adapter."""
    return query(root, question, context=context, channel=channel, release_id=release_id,
                 as_of=as_of, max_hops=max_hops, judge=judge, stop_policy=stop_policy,
                 space=space, category=category)


def sample_demo(root: Path, run_id=None) -> dict:
    """Show a real missing fact at hop zero and its recovery through expansion."""
    workflow = run_pipeline(root, run_id, sample=True)
    release_id = workflow["stages"]["publish"]["release_id"]
    question = "孩子已符合免费携带条件，但想单独坐一个座位，买票要准备什么？"
    options = {"channel": "demo", "release_id": release_id, "candidate_k": 1}
    baseline = query(root, question, max_hops=0, **options)
    expanded = query(root, question, max_hops=2, save=True, **options)
    passed = (
        baseline["action"] != "answer_from_evidence"
        and expanded["action"] == "answer_from_evidence"
        and len(expanded["trace"]) >= 2
        and any(row["new_facts"] for row in expanded["trace"][1:])
    )
    report = {"check": "pass" if passed else "fail", "workflow": workflow,
              "baseline": baseline, "expanded": expanded}
    report_path = root / "runtime/reports/latest-sample-demo.json"
    write(report_path, report)
    markdown = "\n".join([
        "pass" if passed else "fail: multi-hop comparison failed", "",
        "# ICM 与多跳检索运行结果", "",
        f"- 工作流：`{workflow['run_id']}`",
        f"- 演示发布：`{release_id}`",
        "- 政策状态：草稿演示，尚未完成业务审核。",
        "- 模型调用：0；评分器：RuleEvidenceJudge。", "",
        "## 同一问题、相同初查预算的对照", "",
        question, "",
        f"- 单轮：`{baseline['action']}`，缺口：`{baseline['missing_facts']}`。",
        f"- 多跳：`{expanded['action']}`，实际检索轮数：{len(expanded['trace'])}。",
        "", "## 草稿证据答复", "", expanded["answer"], "",
        "## 证据链", "",
        *[f"- 第 {row['hop']} 跳新增事实：`{row['new_facts']}`。" for row in expanded["trace"]],
        "", "完整候选、评分、来源和扩展理由见同目录 `latest-sample-demo.json`。", "",
    ])
    (report_path.parent / "latest-demo.md").write_text(markdown, encoding="utf-8")
    if not passed:
        raise ValueError(f"Multi-hop demo failed; inspect {report_path}")
    return {
        "check": "pass", "workflow_run_id": workflow["run_id"], "release_id": release_id,
        "baseline_missing_facts": baseline["missing_facts"],
        "retrieval_rounds": len(expanded["trace"]), "answer": expanded["answer"],
        "policy_status": expanded["policy_status"], "report": str(report_path),
    }


def document_options(commands):
    """Keep file receipt, classification, draft editing and activation separate."""
    command = commands.add_parser("document", help="Manage the document library")
    command.add_argument("--space", required=True)
    actions = command.add_subparsers(dest="operation", required=True)
    categories = actions.add_parser("categories")
    categories.add_argument("--add")
    upload = actions.add_parser("upload")
    upload.add_argument("path", type=Path)
    upload.add_argument("--document-id", help="Add a version of this document")
    upload.add_argument("--category", help="Use or create this category; defaults to 默认分类")
    actions.add_parser("list")
    classify = actions.add_parser("classify")
    classify.add_argument("version_id")
    classify.add_argument("--category", required=True)
    classify.add_argument("--kind")
    classify.add_argument("--title")
    classify.add_argument("--tag", action="append")
    classify.add_argument("--source-url")
    processing = actions.add_parser("prepare")
    processing.add_argument("version_id")
    processing.add_argument("--ocr", action=argparse.BooleanOptionalAction, default=True)
    processing.add_argument("--notes", action="store_true")
    processing.add_argument("--encoding", default="auto")
    processing.add_argument("--languages", default="eng")
    actions.add_parser("check").add_argument("run_id")
    actions.add_parser("publish-demo").add_argument("run_id")
    warming = actions.add_parser("warm-search")
    warming.add_argument("--release", help="Prepare a specific historical release")


def manage_document(root, args):
    """The CLI passes a stream to the same intake interface a future upload form can use."""
    access, context = maintenance_identity(root, args)
    create = args.operation == "upload" or (args.operation == "categories" and args.add is not None)
    if not (root / "library" / args.space / "catalog.sqlite").exists():
        if not create:
            raise ValueError("Unknown document space")
        context.require("spaces.create")
        with library(root, args.space, create=True):
            pass
        access.grant_space(context.principal_id, args.space, "manage")
        context = access.authenticate(load(args.credential_file)["token"])
    access.require_space(context, args.space, manage=True)
    access.audit(context, "cli.document." + args.operation, space=args.space)
    with library(root, args.space, create=create) as store:
        if args.operation == "categories":
            return store.categories(args.add)
        if args.operation == "upload":
            from kb_http_access import preflight_upload
            with args.path.open("rb") as stream:
                preflight_upload(access, context, store, stream, args.document_id)
                result = store.upload(args.path.name, stream, document_id=args.document_id, category=args.category)
            with access.connect() as db:
                known = db.execute("SELECT 1 FROM document_access WHERE space=? AND document=?",
                                   (args.space, result["document_id"])).fetchone()
            if not known:
                access.register_document(context, args.space, result["document_id"])
            return result
        if args.operation == "list":
            return store.versions()
        if args.operation == "warm-search":
            return warm_search(store, args.release)
        if args.operation == "classify":
            return store.classify(args.version_id, args.category, title=args.title, kind=args.kind,
                                  tags=args.tag, source_url=args.source_url)
        if args.operation == "prepare":
            return prepare(store, args.version_id, options={
                "ocr": args.ocr, "notes": args.notes, "encoding": args.encoding, "languages": args.languages,
            })
        if args.operation == "check":
            return check_draft(store, args.run_id)
        if args.operation == "publish-demo":
            return publish_demo(store, args.run_id)
        raise ValueError("Unknown document operation")


def maintenance_identity(root, args):
    """CLI management is explicit; filesystem locality is not an implicit application role."""
    from kb_access import AccessStore
    if not args.credential_file:
        raise ValueError("Document CLI requires --credential-file; initialize with mcp_admin.py bootstrap")
    access = AccessStore(root)
    context = access.authenticate(load(args.credential_file)["token"])
    context.require("documents.manage")
    return access, context


def parser() -> argparse.ArgumentParser:
    """Expose reproducible stage commands without requiring a web service."""
    argument_parser = argparse.ArgumentParser(description=__doc__)
    argument_parser.add_argument("--root", type=Path, default=ROOT)
    argument_parser.add_argument("--config-file", type=Path, help="Explicit configuration fixture for testing/development")
    argument_parser.add_argument("--credential-file", type=Path, help="Personal credential JSON for document maintenance")
    commands = argument_parser.add_subparsers(dest="command", required=True)
    document_options(commands)
    for name in ["ingest", "curate", "validate", "publish", "pipeline", "demo"]:
        command = commands.add_parser(name)
        command.add_argument("--run-id", required=name in {"curate", "validate", "publish"})
        if name in {"ingest", "pipeline", "demo"}:
            command.add_argument("--sample", action="store_true", help="Run the legacy FAQ regression fixture")
        if name in {"publish", "pipeline"}:
            command.add_argument("--channel", choices=["demo", "production"], default="demo")
            command.add_argument("--review", type=Path)
    ask = commands.add_parser("ask")
    ask.add_argument("question")
    ask.add_argument("--channel", choices=["demo", "production"], default="production")
    ask.add_argument("--release")
    ask.add_argument("--space", help="Search an uploaded document space")
    ask.add_argument("--category", help="Limit document search to one confirmed category")
    ask.add_argument("--context", default="{}")
    ask.add_argument("--task")
    ask.add_argument("--as-of")
    ask.add_argument("--candidate-k", type=int)
    ask.add_argument("--max-hops", type=int)
    ask.add_argument("--judge", choices=["rules", "jev"], default="rules")
    ask.add_argument("--stop-policy", choices=["budget", "converged"])
    ask.add_argument("--save-trace", action="store_true")
    evaluation = commands.add_parser("evaluate")
    evaluation.add_argument("--release")
    evaluation.add_argument("--candidate-k", type=int)
    evaluation.add_argument("--judge", choices=["rules", "jev"], default="rules")
    evaluation.add_argument("--cases", type=Path, help="Frozen independent cases for --judge jev")
    evaluation.add_argument("--stop-policy", choices=["budget", "converged"])
    evaluation.add_argument("--experiment-dir", type=Path, help="Keep immutable before/after comparison artifacts")
    commands.add_parser("status")
    return argument_parser


def main() -> int:
    """Return nonzero for failed workflow checks or release integrity failures."""
    args = parser().parse_args()
    root = args.root.resolve()
    try:
        if root == ROOT.resolve():
            from kb_config import initialize
            initialize(fixture=args.config_file)
        from kb_config import setting
        for name, key, default in (("candidate_k", "kb.retrieval.candidate-k", 20),
                                   ("max_hops", "kb.retrieval.max-hops", 2),
                                   ("stop_policy", "kb.retrieval.stop-policy", "converged")):
            if hasattr(args, name) and getattr(args, name) is None:
                setattr(args, name, setting(key, default))
        if args.command == "document":
            result = manage_document(root, args)
        elif args.command == "demo":
            if args.sample:
                result = sample_demo(root, args.run_id)
            else:
                workflow = run_pipeline(root, args.run_id)
                result = {**workflow["stages"]["publish"], "workflow_run_id": workflow["run_id"],
                          **evaluate(root, open_search, workflow["stages"]["publish"]["release_id"])}
        elif args.command == "pipeline":
            result = run_pipeline(root, args.run_id, args.channel, args.review, sample=args.sample)
        elif args.command == "ask":
            if args.space:
                access, identity = maintenance_identity(root, args)
                access.require_space(identity, args.space, manage=True)
            context = json.loads(args.context)
            if not isinstance(context, dict):
                raise ValueError("Context must be a JSON object")
            result = query(
                root, args.question, channel=args.channel, release_id=args.release,
                context=context, task=args.task, as_of=args.as_of,
                candidate_k=args.candidate_k, max_hops=args.max_hops, save=args.save_trace, judge=args.judge,
                stop_policy=args.stop_policy, space=args.space, category=args.category,
            )
        elif args.command == "status":
            releases = root / "runtime/releases"
            result = {
                channel: load(releases / f"current-{channel}.json")
                if (releases / f"current-{channel}.json").exists() else None
                for channel in ["demo", "production"]
            }
        elif args.command == "evaluate":
            def progress(done, total, case_id, result):
                """Report long local-model evaluations without mixing progress into JSON stdout."""
                print(
                    f"[{done}/{total}] {case_id}: evidence={result['evidence_complete']} "
                    f"action={result['route_ok']} degraded={result['degraded']} "
                    f"ms={result['elapsed_ms']:.0f}", file=sys.stderr, flush=True,
                )

            result = evaluate(root, open_search, args.release, candidate_k=args.candidate_k,
                              judge=args.judge, cases_path=args.cases, progress=progress,
                              stop_policy=args.stop_policy, experiment_dir=args.experiment_dir)
        else:
            pipeline = Pipeline(root, args.run_id)
            if args.command == "publish":
                output = pipeline.publish(args.channel, args.review)
            elif args.command == "ingest":
                output = pipeline.ingest(sample=args.sample)
            else:
                output = getattr(pipeline, args.command)()
            result = {"run_id": pipeline.run_id, **output}
    except (AccessDenied, OSError, ValueError, KeyError, RuntimeError, FloatingPointError, sqlite3.Error) as error:
        print(json.dumps({"check": "fail", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
