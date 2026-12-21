#!/usr/bin/env python3
"""Build the customer-service knowledge dataset with no historical train dependency."""

from __future__ import annotations

import argparse
import json
import zipfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from build_railway_large import file_hash, line, policy_records, read_lines, save_rows, source_registry, split_for
from prepare_data import digest
from railway_large_qa import generate, child_ticket_counts, luggage_limits
from railway_large_sources import AS_OF, CUSTOMER_OUTPUT, ROOT, parse_stations, read_json, write_json


def build(directory: Path) -> dict:
    """Create station facts, FAQ and the declared 2026 policy version only."""
    acquisition = read_json(directory / "acquisition.json")
    forbidden = {"trains", "law-index", "policy-index"}
    if any(source["id"] in forbidden or source["role"] == "archival_policy_requires_review"
           for source in acquisition["sources"]):
        raise ValueError("Use customer-only acquisition; historical sources are not required")
    sources = source_registry(directory)
    stations = parse_stations((directory / "raw/stations.js").read_text(encoding="utf-8-sig"))
    clauses, documents = policy_records(directory, sources)
    faqs = list(read_lines(ROOT / "datasets/12306-faq-v1/faq.jsonl"))
    corpus = {}
    for station in stations:
        station.update({"source_ids": ["stations"], "record_type": "station",
                        "temporal_status": "station_roster_snapshot", "retrieved_at": AS_OF})
        corpus[station["id"]] = {
            **station, "title": station["name"] + " / " + station["telecode"],
            "text": f"站名：{station['name']}；电报码：{station['telecode']}；"
                    f"拼音：{station['pinyin']}；缩写：{station['abbreviation']}；"
                    f"官方站表城市字段：{station['source_city_label'] or '空'}。",
        }
    for clause in clauses:
        if clause["source_id"] != "current-rules":
            raise ValueError("Archived policy is not part of the customer corpus")
        corpus[clause["id"]] = clause
    for faq in faqs:
        corpus[faq["id"]] = {
            **faq, "title": faq["question"], "text": faq["answer"],
            "source_ids": ["faq-" + reference["page_id"] for reference in faq["sources"]],
            "record_type": "official_faq", "temporal_status": "faq_snapshot_unreviewed",
        }
    save_rows(directory / "corpus.jsonl", sorted(corpus.values(), key=lambda item: item["id"]))
    save_rows(directory / "structured/stations.jsonl", stations)
    save_rows(directory / "structured/policy_passages.jsonl", clauses)
    save_rows(directory / "structured/official_faq.jsonl", faqs)
    write_json(directory / "sources.json", list(sources.values()))
    write_json(directory / "documents/index.json", documents)
    qa_directory = directory / "qa"
    qa_directory.mkdir(parents=True, exist_ok=True)
    counts, origins, tasks = Counter(), Counter(), Counter()
    questions = {}
    with ExitStack() as stack:
        streams = {split: stack.enter_context((qa_directory / f"{split}.jsonl").open("wb"))
                   for split in ["train", "dev", "test"]}
        # Empty train input makes the generator independent of all train snapshots.
        for record in generate(stations, [], faqs, clauses):
            question_id = digest("".join(record["question"].split()).encode("utf-8"))
            answer_hash = digest(record["answer"].encode("utf-8"))
            if question_id in questions:
                if questions[question_id] != answer_hash:
                    raise ValueError("Ambiguous generated question")
                continue
            questions[question_id] = answer_hash
            if set(record["evidence_ids"]) - corpus.keys():
                raise ValueError("Missing factual reference")
            split = split_for(record["group_id"])
            record.update({"dataset_id": "xin12306-customer-service-large-v1", "split": split, "as_of": AS_OF})
            streams[split].write(line(record))
            counts[split] += 1
            origins[record["origin"]] += 1
            tasks[record["task_type"]] += 1
    if sum(counts.values()) < 100000:
        raise ValueError("Customer-service QA must exceed 100,000 without historical train data")
    artifacts = [
        path for path in directory.rglob("*") if path.is_file()
        and path.name not in {"manifest.json", "quality.json"}
        and path.suffix in {".jsonl", ".txt", ".json"}
        and "raw" not in path.relative_to(directory).parts
    ]
    manifest = {
        "dataset_id": "xin12306-customer-service-large-v1", "as_of": AS_OF,
        "profile": "customer_service_only",
        "factual_records": len(corpus), "station_records": len(stations),
        "business_rule_and_faq_records": len(clauses) + len(faqs),
        "official_faq": len(faqs), "declared_2026_rule_articles": len(clauses),
        "derived_qa_count": sum(counts.values()), "qa_partitions": dict(counts),
        "qa_origin_counts": dict(origins), "qa_task_counts": dict(sorted(tasks.items())),
        "raw_source_files": len(sources), "historical_train_rows": 0,
        "archival_policy_records": 0, "policy_review": "pending",
        "source_disjoint_evaluation": False, "scenario_group_disjoint": True,
        "artifact_sha256": {str(path.relative_to(directory)): file_hash(path) for path in sorted(artifacts)},
    }
    write_json(directory / "manifest.json", manifest)
    return manifest


def check(directory: Path) -> dict:
    """Check every record, citation, composition and declared-rule result."""
    manifest = read_json(directory / "manifest.json")
    source_ids = set()
    for source in read_json(directory / "sources.json"):
        if source["id"] == "trains" or source["role"] == "archival_policy_requires_review":
            raise ValueError("Historical source in customer-service dataset")
        if file_hash(directory / source["snapshot"]) != source["sha256"]:
            raise ValueError(f"Source checksum mismatch: {source['id']}")
        source_ids.add(source["id"])
    for name, expected in manifest["artifact_sha256"].items():
        if file_hash(directory / name) != expected:
            raise ValueError(f"Artifact checksum mismatch: {name}")
    corpus = {record["id"]: record for record in read_lines(directory / "corpus.jsonl")}
    if len(corpus) != manifest["factual_records"]:
        raise ValueError("Factual record count differs from manifest")
    for record in corpus.values():
        if not record["text"] or set(record["source_ids"]) - source_ids:
            raise ValueError("Missing corpus provenance")
        if record["record_type"] not in {"station", "official_faq", "policy_passage"}:
            raise ValueError("Unexpected record type in customer-service corpus")
        if record["record_type"] == "policy_passage" and record["source_id"] != "current-rules":
            raise ValueError("Historical policy in customer-service corpus")
    ids, questions, groups, counts = set(), set(), {}, Counter()
    simulations, compositions = 0, 0
    for split in ["train", "dev", "test"]:
        for record in read_lines(directory / f"qa/{split}.jsonl"):
            question_id = digest("".join(record["question"].split()).encode("utf-8"))
            if record["id"] in ids or question_id in questions or record["split"] != split:
                raise ValueError("Duplicate question/id or wrong split")
            ids.add(record["id"])
            questions.add(question_id)
            if not record["evidence_ids"] or set(record["evidence_ids"]) - corpus.keys():
                raise ValueError("Missing QA evidence")
            if groups.setdefault(record["group_id"], split) != split:
                raise ValueError("Scenario variants crossed QA partitions")
            parameters = record["parameters"]
            if record["origin"] == "rule_simulation":
                simulations += 1
                if record["task_type"] == "child_ticket_rule_simulation":
                    value = child_ticket_counts(parameters["age_on_travel_date"], parameters["ticketed_adults"],
                                                parameters["children_same_age"], parameters["separate_seats_for_all"])
                    if value != parameters["expected_counts"]:
                        raise ValueError("Incorrect child simulation")
                elif record["task_type"] == "baggage_rule_simulation":
                    value = luggage_limits(parameters["passenger"], parameters["emu"], parameters["total_kg"],
                                           parameters["heaviest_piece_kg"], parameters["largest_piece_dimension_sum_cm"])
                    if value != parameters["expected_limits"]:
                        raise ValueError("Incorrect baggage simulation")
                else:
                    raise ValueError("Unknown simulation rule")
            elif record["origin"] == "source_composition":
                compositions += 1
                selected = [corpus[record_id] for record_id in record["evidence_ids"]]
                if len(selected) not in {2, 3} or any(row["record_type"] != "official_faq" for row in selected):
                    raise ValueError("Invalid multi-FAQ scenario")
                if len({row["scope"] for row in selected}) != 1 or len({row["category"] for row in selected}) != 1:
                    raise ValueError("Composition mixes scopes or unrelated categories")
                expected = "\n\n".join(
                    f"问题{index + 1}：{row['question']}\n来源中的回答：{row['answer']}"
                    for index, row in enumerate(selected)
                )
                if record["answer"] != expected:
                    raise ValueError("Composed answer differs from its source")
            elif record["origin"] != "source_template":
                raise ValueError("Unrecognized QA origin")
            counts[split] += 1
    if dict(counts) != manifest["qa_partitions"]:
        raise ValueError("QA counts differ from manifest")
    result = {
        "check": "pass", "all_factual_records_checked": len(corpus),
        "all_qa_checked": len(ids), "rule_scenarios_checked": simulations,
        "source_compositions_checked": compositions, "historical_train_rows": 0,
        "source_versions_and_references": "pass", "question_uniqueness": "pass",
        "scenario_group_split": "pass", "policy_review": "pending",
    }
    write_json(directory / "quality.json", result)
    return result


def package(directory: Path) -> Path:
    """Deliver only the customer corpus; no dated train rows are packaged."""
    check(directory)
    target = directory.parent / "railway-customer-service-v1.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_file() and not path.name.startswith("."):
                archive.write(path, str(Path("railway-customer-service-v1") / path.relative_to(directory)))
    target.with_suffix(".zip.sha256").write_text(file_hash(target) + "  " + target.name + "\n", encoding="ascii")
    return target


def main() -> int:
    """Keep build, full validation and portable export individually reproducible."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build", "check", "package"])
    parser.add_argument("--output", type=Path, default=CUSTOMER_OUTPUT)
    args = parser.parse_args()
    try:
        if args.command == "build":
            manifest = build(args.output.resolve())
            result = {key: manifest[key] for key in [
                "profile", "factual_records", "business_rule_and_faq_records", "station_records",
                "derived_qa_count", "qa_partitions", "qa_origin_counts", "historical_train_rows",
            ]}
        elif args.command == "check":
            result = check(args.output.resolve())
        else:
            result = {"archive": str(package(args.output.resolve()))}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"check": "fail", "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
