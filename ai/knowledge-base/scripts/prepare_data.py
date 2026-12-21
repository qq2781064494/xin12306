#!/usr/bin/env python3
"""Build and verify the offline seed datasets using only the standard library."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = {
    "answer_from_evidence",
    "ask_clarification",
    "requires_tool",
    "refuse_unsupported",
    "request_policy_review",
}


def digest(content: bytes) -> str:
    """Identify exact input bytes, independently of filesystem timestamps."""
    return hashlib.sha256(content).hexdigest()


def read_json(path: Path):
    """Read structured inputs without executing any downloaded repository code."""
    return json.loads(path.read_text(encoding="utf-8"))


def clean_text(value: str) -> str:
    """Normalize HTML layout whitespace while preserving sentence boundaries."""
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


class FAQParser(HTMLParser):
    """Extract numbered FAQ pairs only from the official page's q-list."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.list_depth = 0
        self.skip_depth = 0
        self.capture = None
        self.buffer = []
        self.question = None
        self.answer_line = None
        self.records = []

    def handle_starttag(self, tag, attrs):
        """Exclude the navigation lists and all script/style content."""
        attributes = dict(attrs)
        if tag == "ul":
            if self.list_depth:
                self.list_depth += 1
            elif "q-list" in attributes.get("class", "").split():
                self.list_depth = 1
        if not self.list_depth:
            return
        if tag in {"script", "style"}:
            self.skip_depth += 1
        elif tag in {"dt", "dd"}:
            self.capture, self.buffer = tag, []
            if tag == "dd":
                self.answer_line = self.getpos()[0]
        elif tag in {"br", "p", "li"} and self.capture:
            self.buffer.append("\n")

    def handle_endtag(self, tag):
        """Retain the question number as the stable locator within a snapshot."""
        if not self.list_depth:
            return
        if tag in {"script", "style"}:
            self.skip_depth = max(0, self.skip_depth - 1)
        if tag == self.capture:
            text = clean_text("".join(self.buffer))
            if tag == "dt":
                match = re.match(r"^(\d+)[.．、]\s*(.+)$", text)
                self.question = (int(match[1]), match[2]) if match else None
            elif self.question and text:
                number, question = self.question
                self.records.append((number, question, text, self.answer_line))
                self.question = None
            self.capture, self.buffer = None, []
        if tag == "ul":
            self.list_depth -= 1

    def handle_data(self, data):
        """HTMLParser also decodes entities such as nonbreaking spaces."""
        if self.capture and not self.skip_depth:
            self.buffer.append(data)


def json_bytes(value) -> bytes:
    """Stable serialization makes generated output reproducible."""
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def jsonl_bytes(records) -> bytes:
    """Keep one complete JSON object per line for streaming consumers."""
    return "".join(
        json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
        for item in records
    ).encode("utf-8")


def scenario_split(group: str) -> str:
    """Keep related scenario variants together; this is not a blind benchmark."""
    return "dev" if int(digest(group.encode("utf-8"))[:8], 16) % 2 == 0 else "test"


def assemble(root: Path) -> tuple[dict[str, bytes], dict]:
    """Verify raw provenance before creating any derived artifact."""
    registry = read_json(root / "data/sources.json")
    annotations = read_json(root / "data/annotations.json")
    benchmark = read_json(root / "data/benchmark-cases.json")
    faq_records, chunks, source_counts = [], [], {}

    for source in registry["sources"]:
        path = (root / source["snapshot"]).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError(f"Snapshot outside workspace: {source['source_id']}")
        snapshot = path.read_bytes()
        if digest(snapshot) != source["sha256"]:
            raise ValueError(f"Snapshot checksum mismatch: {source['source_id']}")
        parser = FAQParser()
        parser.feed(snapshot.decode("utf-8-sig"))
        if len(parser.records) != source["expected_faq_count"]:
            raise ValueError(f"Unexpected FAQ count: {source['source_id']}")
        source_counts[source["source_id"]] = len(parser.records)
        for number, question, answer, line in parser.records:
            faq_id = f"FAQ-{source['source_id']}-{number:02d}"
            flags = annotations["review_flags"].get(faq_id, [])
            record = {
                "id": faq_id,
                "dataset_id": registry["dataset_id"],
                "source_id": source["source_id"],
                "source_url": source["url"],
                "source_sha256": source["sha256"],
                "source_locator": f"q-list FAQ {number}, answer starts at HTML line {line}",
                "question": question,
                "answer": answer,
                "answer_sha256": digest(answer.encode("utf-8")),
                "topic": source["topic"],
                "origin": "official_web_extracted",
                "scope": "ordinary_domestic_rail",
                "retrieved_at": source["retrieved_at"],
                "effective_from": source["effective_from"],
                "effective_to": source["effective_to"],
                "status": annotations["global_status"],
                "review_status": "source_extracted_policy_unreviewed",
                "review_flags": flags,
            }
            faq_records.append(record)
            # Keep the whole answer together so exceptions and negations survive.
            chunks.append({
                "id": f"CHUNK-{source['source_id']}-{number:02d}-01",
                "faq_id": faq_id,
                "source_id": source["source_id"],
                "title": question,
                "text": answer,
                "char_start": 0,
                "char_end": len(answer),
                "text_sha256": record["answer_sha256"],
                "scope": record["scope"],
                "topic": record["topic"],
                "status": record["status"],
                "review_status": record["review_status"],
                "review_flags": flags,
                "source_locator": record["source_locator"],
                "retrieved_at": record["retrieved_at"],
                "effective_from": record["effective_from"],
                "effective_to": record["effective_to"],
            })

    faq_ids = {item["id"] for item in faq_records}
    if len(faq_ids) != len(faq_records):
        raise ValueError("Duplicate FAQ identifiers")
    if set(annotations["review_flags"]) - faq_ids:
        raise ValueError("Review annotation refers to an unknown FAQ")
    for edge in annotations["links"]:
        if edge["from"] not in faq_ids or edge["to"] not in faq_ids:
            raise ValueError(f"Broken knowledge link: {edge}")

    cases, seen_ids, seen_questions = [], set(), set()
    for original in benchmark["cases"]:
        case = dict(original)
        if case["id"] in seen_ids or case["question"] in seen_questions:
            raise ValueError(f"Duplicate benchmark case: {case['id']}")
        seen_ids.add(case["id"])
        seen_questions.add(case["question"])
        if case["expected_action"] not in ACTIONS:
            raise ValueError(f"Unknown expected action: {case['id']}")
        if set(case["expected_faq_ids"]) - faq_ids:
            raise ValueError(f"Unknown expected evidence: {case['id']}")
        if not case["key_points"]:
            raise ValueError(f"Missing assessment criteria: {case['id']}")
        if case["expected_action"] == "answer_from_evidence" and not case["expected_faq_ids"]:
            raise ValueError(f"Answer case has no source: {case['id']}")
        if case["category"] == "multi_hop" and len(case["expected_faq_ids"]) < 2:
            raise ValueError(f"Multi-hop case has fewer than two sources: {case['id']}")
        case.update({
            "dataset_id": benchmark["dataset_id"],
            "origin": benchmark["origin"],
            "review_status": benchmark["review_status"],
            "as_of": benchmark["as_of"],
            "split": scenario_split(case["group"]),
        })
        cases.append(case)

    dev = [case for case in cases if case["split"] == "dev"]
    test = [case for case in cases if case["split"] == "test"]
    if not dev or not test:
        raise ValueError("Both development and test splits must be nonempty")
    if {case["group"] for case in dev} & {case["group"] for case in test}:
        raise ValueError("Scenario group leaked across query splits")

    # Evaluation labels remain outside the evidence directory by construction.
    artifacts = {
        "data/processed/official_faq.jsonl": jsonl_bytes(faq_records),
        "data/processed/evidence_chunks.jsonl": jsonl_bytes(chunks),
        "data/processed/knowledge_links.jsonl": jsonl_bytes(annotations["links"]),
        "data/evaluation/dev.jsonl": jsonl_bytes(dev),
        "data/evaluation/test.jsonl": jsonl_bytes(test),
    }
    preview = ["# 官方FAQ数据预览", "", "由脚本生成；事实来源为本地网页快照，政策审核状态均为 draft。", ""]
    for item in faq_records:
        preview.extend([
            f"## {item['id']} {item['question']}", "",
            item["answer"], "",
            f"来源：{item['source_url']}", "",
            f"复核标记：{', '.join(item['review_flags']) or '无专项标记；仍需业务审核'}", "",
        ])
    artifacts["data/processed/faq-preview.md"] = ("\n".join(preview) + "\n").encode("utf-8")
    summary = {
        "dataset_version": "0.1",
        "as_of": registry["as_of"],
        "original_railbench_downloaded": False,
        "original_12306faq_downloaded": False,
        "faq_count": len(faq_records),
        "source_count": len(registry["sources"]),
        "source_counts": source_counts,
        "evidence_chunk_count": len(chunks),
        "knowledge_link_count": len(annotations["links"]),
        "benchmark_count": len(cases),
        "benchmark_category_counts": dict(sorted(Counter(case["category"] for case in cases).items())),
        "query_split_counts": {"dev": len(dev), "test": len(test)},
        "faq_with_review_flags": sum(bool(item["review_flags"]) for item in faq_records),
        "published_faq_count": 0,
        "status": "prepared_for_offline_development_pending_policy_review",
        "checks": {
            "source_checksums": "pass",
            "html_faq_extraction_counts": "pass",
            "faq_id_uniqueness": "pass",
            "evidence_references": "pass",
            "knowledge_links": "pass",
            "scenario_group_split": "pass",
            "evaluation_labels_outside_evidence": "pass",
        },
        "input_sha256": {
            name: digest((root / name).read_bytes())
            for name in ["data/sources.json", "data/annotations.json", "data/benchmark-cases.json"]
        },
        "artifact_sha256": {name: digest(content) for name, content in artifacts.items()},
        "limitations": [
            "Not the original RailBench-12306 or 64,700-pair FAQ research dataset.",
            "Retrieval dates are not policy effective dates.",
            "Source extraction validation is not expert policy review.",
            "Query splits are authored smoke tests, not independent benchmark results.",
            "No realtime train, fare, inventory or personal order records are included.",
        ],
    }
    artifacts["data/manifest.json"] = json_bytes(summary)
    return artifacts, summary


def main() -> int:
    """Build explicitly, or verify every generated byte without modifying files."""
    argument_parser = argparse.ArgumentParser(description=__doc__)
    argument_parser.add_argument("command", choices=["build", "check"])
    args = argument_parser.parse_args()
    try:
        artifacts, summary = assemble(ROOT)
        for name, content in artifacts.items():
            path = ROOT / name
            if args.command == "build":
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            elif not path.exists() or path.read_bytes() != content:
                raise ValueError(f"Missing or modified generated artifact: {name}")
    except (OSError, ValueError, KeyError) as error:
        print(f"fail: {error}")
        return 1
    print(json.dumps({
        "check": "pass",
        "command": args.command,
        "faq_count": summary["faq_count"],
        "chunk_count": summary["evidence_chunk_count"],
        "benchmark_count": summary["benchmark_count"],
        "query_split_counts": summary["query_split_counts"],
        "status": summary["status"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
