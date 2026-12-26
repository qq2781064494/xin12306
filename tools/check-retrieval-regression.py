#!/usr/bin/env python3
"""Offline regression only: compare current search with immutable archived evidence."""

import json
from pathlib import Path
import statistics
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "ai/knowledge-base"
sys.path.insert(0, str(KB / "scripts"))
from benchmark_document_search import canonical
from kb_documents import library, file_digest
from kb_document_search import search_documents

archive = KB / "runtime/experiments/document-search-cache-01"
manifest = json.loads((archive / "manifest.json").read_text())
for relative, fingerprint in manifest["files"].items():
    if file_digest(archive / "corpus" / relative) != fingerprint:
        raise SystemExit("Frozen corpus changed; comparison aborted")
previous = json.loads((archive / "after.json").read_text())
rows = []
for item in previous["warm"]:
    case = item["case"]
    durations = []
    for _ in range(3):
        start = perf_counter()
        with library(archive / "corpus", case["space"]) as catalog:
            result = search_documents(catalog, case["question"], **{
                key:value for key,value in case.items() if key not in {"id","space","question"}})
        durations.append((perf_counter() - start) * 1000)
    rows.append({"id":case["id"], "equal":canonical(result) == item["result"],
                 "elapsed_ms":statistics.median(durations)})
report = {"cases":len(rows), "equal":sum(row["equal"] for row in rows),
          "median_ms":statistics.median(row["elapsed_ms"] for row in rows), "rows":rows,
          "note":"Compared to archived results; historical latency is not a simultaneous control"}
target = KB / "runtime/experiments/config-refactor-01/retrieval-regression.json"
target.write_text(json.dumps(report, indent=2, ensure_ascii=False))
print(json.dumps({key:value for key,value in report.items() if key != "rows"}, ensure_ascii=False))
raise SystemExit(0 if report["equal"] == report["cases"] else 1)
