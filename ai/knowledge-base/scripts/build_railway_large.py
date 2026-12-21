#!/usr/bin/env python3
"""Build a large source-backed railway corpus and separately labelled synthetic QA."""

from __future__ import annotations

import argparse
import json
import shutil
import zipfile
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path

from prepare_data import digest, json_bytes
from collect_official_faq import build as verify_faq_dataset
from railway_large_qa import generate, child_ticket_counts, luggage_limits
from railway_large_sources import (
    AS_OF, OUTPUT, ROOT, archive_text, article_chunks, identifier, parse_stations,
    parse_trains, read_json, rendered_js_text, write_json,
)

DATASET_ID = "xin12306-railway-large-v1"


def line(value: dict) -> bytes:
    """Stream compact JSONL instead of keeping all serialized examples in RAM."""
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def read_lines(path: Path):
    """Read records one at a time for full-dataset validation."""
    with path.open(encoding="utf-8") as stream:
        for value in stream:
            if value.strip():
                yield json.loads(value)


def file_hash(path: Path) -> str:
    """Hash large exports without allocating another complete file buffer."""
    import hashlib
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def save_rows(path: Path, records) -> int:
    """Write only generated data files and return their actual record counts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("wb") as stream:
        for record in records:
            stream.write(line(record))
            count += 1
    return count


def source_registry(directory: Path) -> dict:
    """Verify downloaded bytes and copy the earlier FAQ sources into this package."""
    registry = read_json(directory / "acquisition.json")
    sources = {source["id"]: dict(source) for source in registry["sources"]}
    for source in sources.values():
        path = directory / source["snapshot"]
        if file_hash(path) != source["sha256"]:
            raise ValueError(f"Source checksum mismatch: {source['id']}")
    faq_root = ROOT / "datasets/12306-faq-v1"
    verify_faq_dataset(faq_root, check=True)
    for source in read_json(faq_root / "sources.json"):
        source_id = "faq-" + source["page_id"]
        path = directory / "raw/faq" / (source["page_id"] + ".html")
        path.parent.mkdir(parents=True, exist_ok=True)
        original = faq_root / source["snapshot"]
        if file_hash(original) != source["sha256"]:
            raise ValueError(f"FAQ source changed: {source_id}")
        shutil.copyfile(original, path)
        sources[source_id] = {
            "id": source_id, "url": source["url"], "title": source["topic"],
            "snapshot": str(path.relative_to(directory)), "sha256": source["sha256"],
            "retrieved_at": source["retrieved_at"], "role": "official_faq",
        }
    return sources


def policy_records(directory: Path, sources: dict) -> tuple[list[dict], list[dict]]:
    """Export article-sized passages, with historical policies kept distinguishable."""
    clauses, documents = [], []
    for source in sources.values():
        if source["role"] not in {"current_policy_text", "archival_policy_requires_review"}:
            continue
        content = (directory / source["snapshot"]).read_text(encoding="utf-8-sig")
        try:
            text = rendered_js_text(content) if source["id"] == "current-rules" else archive_text(content)
        except ValueError as error:
            raise ValueError(f"{source['id']} ({source['title']}): {error}") from error
        if len(text) < 20:
            raise ValueError(f"Document has no usable article text: {source['id']}")
        text_path = directory / "documents" / (source["id"] + ".txt")
        text_path.parent.mkdir(parents=True, exist_ok=True)
        text_path.write_text(text + "\n", encoding="utf-8")
        status = "declared_2026_rule_version" if source["id"] == "current-rules" else "archival_policy_requires_review"
        documents.append({
            "id": source["id"], "title": source["title"], "source_url": source["url"],
            "text_file": str(text_path.relative_to(directory)), "characters": len(text),
            "temporal_status": status, "source_sha256": source["sha256"],
        })
        for number, passage in enumerate(article_chunks(text, source["title"]), 1):
            if text[passage["char_start"]:passage["char_end"]] != passage["text"]:
                raise ValueError(f"Incorrect passage source offsets: {source['id']}")
            clauses.append({
                "id": identifier("POLICY", source["id"] + str(passage["char_start"]) + passage["text"]),
                **passage, "source_id": source["id"], "source_ids": [source["id"]],
                "record_type": "policy_passage", "passage_number": number,
                "temporal_status": status,
                "effective_from": "2026-06-01" if source["id"] == "current-rules" else None,
                "review_status": "source_extracted_policy_unreviewed",
            })
    return clauses, documents


def split_for(group: str) -> str:
    """Keep variants of the same scenario together, not whole policy sources."""
    bucket = int(digest(group.encode("utf-8"))[:8], 16) % 100
    return "train" if bucket < 80 else "dev" if bucket < 90 else "test"


def build(directory: Path, minimum_qa=100000) -> dict:
    """Materialize factual records first, then derive separately counted QA."""
    sources = source_registry(directory)
    stations = parse_stations((directory / "raw/stations.js").read_text(encoding="utf-8-sig"))
    trains, dated, train_info = parse_trains((directory / "raw/trains.js").read_text(encoding="utf-8-sig"))
    clauses, documents = policy_records(directory, sources)
    faqs = list(read_lines(ROOT / "datasets/12306-faq-v1/faq.jsonl"))
    corpus, relations = {}, []
    by_name = defaultdict(list)
    for station in stations:
        by_name[station["name"]].append(station)
        station.update({"source_ids": ["stations"], "record_type": "station",
                        "temporal_status": "station_roster_snapshot", "retrieved_at": AS_OF})
        corpus[station["id"]] = {
            **station, "title": station["name"] + " / " + station["telecode"],
            "text": f"车站名称：{station['name']}；电报码：{station['telecode']}；"
                    f"拼音：{station['pinyin']}；拼音缩写：{station['abbreviation']}；"
                    f"官方站表城市字段：{station['source_city_label'] or '空'}。"
                    "本记录只表明站表中的内容，不证明当前开售或列车停靠。",
        }
    missing_endpoints = 0
    for train in trains:
        train.update({"source_ids": ["trains"], "record_type": "historical_train_record"})
        corpus[train["id"]] = {
            **train, "title": train["display_code"] + " / " + train["start_station"] + "—" + train["end_station"],
            "text": f"官方历史车次清单记录：显示编号{train['display_code']}，"
                    f"内部编号{train['internal_train_no']}，始发站{train['start_station']}，"
                    f"终到站{train['end_station']}，源类别键{train['source_category']}。"
                    f"本文件观察日期：{','.join(train['observed_service_dates'])}。"
                    "仅为历史快照，不代表当前运行图、余票、票价或中途停站。",
        }
        for key in ["start_station", "end_station"]:
            matches = by_name[train[key]]
            if len(matches) == 1:
                relations.append({
                    "from": train["id"], "to": matches[0]["id"],
                    "relation": key + "_name_matches_station_snapshot",
                    "temporal_note": "train and station records are different snapshots",
                })
            else:
                missing_endpoints += 1
    for clause in clauses:
        corpus[clause["id"]] = clause
    for faq in faqs:
        record = {
            **faq, "title": faq["question"], "text": faq["answer"],
            "record_type": "official_faq", "temporal_status": "faq_snapshot_unreviewed",
            "source_ids": ["faq-" + reference["page_id"] for reference in faq["sources"]],
        }
        corpus[faq["id"]] = record
    # Link article references only within one document; different versions never merge.
    article_ids = {
        (clause["source_id"], clause["title"].rsplit(" / ", 1)[-1]): clause["id"]
        for clause in clauses
    }
    import re
    for clause in clauses:
        for reference in set(re.findall(r"第[〇零一二三四五六七八九十百千万两0-9]+条", clause["text"])):
            target = article_ids.get((clause["source_id"], reference))
            if target and target != clause["id"]:
                relations.append({"from": clause["id"], "to": target, "relation": "cites_same_document_article"})
    # Preserve the small set of previously curated FAQ dependencies as navigation
    # hints. These links do not assert that one answer proves another answer.
    old_faqs = {
        item["id"]: item for item in read_lines(ROOT / "data/processed/official_faq.jsonl")
    }
    faq_by_reference = {
        (item["question"], reference["url"]): item["id"]
        for item in faqs for reference in item["sources"]
    }
    for edge in read_json(ROOT / "data/annotations.json")["links"]:
        left_faq, right_faq = old_faqs[edge["from"]], old_faqs[edge["to"]]
        left = faq_by_reference.get((left_faq["question"], left_faq["source_url"]))
        right = faq_by_reference.get((right_faq["question"], right_faq["source_url"]))
        if left and right:
            relations.append({"from": left, "to": right, "relation": edge["relation"],
                              "origin": "project_curated_navigation"})
    save_rows(directory / "structured/stations.jsonl", stations)
    save_rows(directory / "structured/train_routes.jsonl", trains)
    save_rows(directory / "structured/dated_services.jsonl", dated)
    save_rows(directory / "structured/policy_passages.jsonl", clauses)
    save_rows(directory / "structured/official_faq.jsonl", faqs)
    save_rows(directory / "corpus.jsonl", sorted(corpus.values(), key=lambda item: item["id"]))
    customer_ids = {
        record_id for record_id, record in corpus.items()
        if record["record_type"] in {"station", "official_faq"}
        or record.get("source_id") == "current-rules"
    }
    save_rows(directory / "customer_service/corpus.jsonl",
              (corpus[record_id] for record_id in sorted(customer_ids)))
    save_rows(directory / "relations.jsonl", relations)
    write_json(directory / "sources.json", list(sources.values()))
    write_json(directory / "documents/index.json", documents)
    partitions, customer_partitions = Counter(), Counter()
    task_counts, origin_counts = Counter(), Counter()
    customer_tasks, customer_origins = Counter(), Counter()
    seen_questions, groups = {}, {}
    duplicate_questions = 0
    (directory / "qa").mkdir(parents=True, exist_ok=True)
    (directory / "customer_service/qa").mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        streams = {
            split: stack.enter_context((directory / f"qa/{split}.jsonl").open("wb"))
            for split in ["train", "dev", "test"]
        }
        customer_streams = {
            split: stack.enter_context((directory / f"customer_service/qa/{split}.jsonl").open("wb"))
            for split in ["train", "dev", "test"]
        }
        for item in generate(stations, trains, faqs, clauses):
            question_key = digest("".join(item["question"].split()).encode("utf-8"))
            answer_hash = digest(item["answer"].encode("utf-8"))
            if question_key in seen_questions:
                if seen_questions[question_key] != answer_hash:
                    raise ValueError(f"Ambiguous generated question: {item['question']}")
                duplicate_questions += 1
                continue
            seen_questions[question_key] = answer_hash
            if not item["evidence_ids"] or set(item["evidence_ids"]) - corpus.keys():
                raise ValueError("Generated example refers to missing evidence")
            split = split_for(item["group_id"])
            item.update({"dataset_id": DATASET_ID, "split": split, "as_of": AS_OF})
            groups[item["group_id"]] = split
            streams[split].write(line(item))
            if set(item["evidence_ids"]).issubset(customer_ids):
                customer_streams[split].write(line(item))
                customer_partitions[split] += 1
                customer_tasks[item["task_type"]] += 1
                customer_origins[item["origin"]] += 1
            partitions[split] += 1
            task_counts[item["task_type"]] += 1
            origin_counts[item["origin"]] += 1
    total_qa = sum(partitions.values())
    if total_qa < minimum_qa:
        raise ValueError(f"Only {total_qa} QA examples; required at least {minimum_qa}")
    if sum(customer_partitions.values()) < minimum_qa:
        raise ValueError("Customer-service QA is too small without historical train records")
    customer_directory = directory / "customer_service"
    customer_source_ids = {
        source_id for record_id in customer_ids for source_id in corpus[record_id]["source_ids"]
    }
    customer_sources = [sources[source_id] for source_id in sorted(customer_source_ids)]
    for source in customer_sources:
        target = customer_directory / source["snapshot"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(directory / source["snapshot"], target)
    write_json(customer_directory / "sources.json", customer_sources)
    customer_relations = [
        edge for edge in relations if edge["from"] in customer_ids and edge["to"] in customer_ids
    ]
    save_rows(customer_directory / "relations.jsonl", customer_relations)
    write_json(customer_directory / "manifest.json", {
        "dataset_id": "xin12306-customer-service-large-v1", "as_of": AS_OF,
        "factual_records": len(customer_ids), "station_records": len(stations),
        "official_faq": len(faqs),
        "declared_2026_rule_articles": sum(item["source_id"] == "current-rules" for item in clauses),
        "derived_qa_count": sum(customer_partitions.values()),
        "qa_partitions": dict(customer_partitions), "qa_task_counts": dict(sorted(customer_tasks.items())),
        "qa_origin_counts": dict(customer_origins), "raw_source_files": len(customer_sources),
        "relations": len(customer_relations), "historical_train_rows": 0,
        "archival_policy_records": 0, "independent_policy_count_is_not_qa_count": True,
        "source_disjoint_evaluation": False, "policy_review": "pending",
        "artifact_sha256": {
            name: file_hash(customer_directory / name)
            for name in ["corpus.jsonl", "relations.jsonl", "sources.json",
                         "qa/train.jsonl", "qa/dev.jsonl", "qa/test.jsonl"]
        },
    })
    manifest = {
        "dataset_id": DATASET_ID, "version": "1.0", "as_of": AS_OF,
        "counts": {
            "distinct_factual_corpus_records": len(corpus),
            "stations": len(stations), "distinct_train_endpoint_records": len(trains),
            "dated_service_records": len(dated), "policy_passages": len(clauses),
            "official_faq": len(faqs), "policy_documents": len(documents),
            "raw_source_files": len(sources), "relations": len(relations),
            "derived_qa_total": total_qa,
            "customer_service_factual_records": len(customer_ids),
            "customer_service_derived_qa": sum(customer_partitions.values()),
        },
        "train_snapshot": train_info,
        "qa_partitions": dict(partitions), "qa_task_counts": dict(sorted(task_counts.items())),
        "customer_service_qa_partitions": dict(customer_partitions),
        "qa_origin_counts": dict(origin_counts), "scenario_groups": len(groups),
        "duplicate_questions_skipped": duplicate_questions,
        "unresolved_train_endpoints_against_newer_station_table": missing_endpoints,
        "independent_factual_records_are_not_qa_count": True,
        "historical_train_records_are_not_live_data": True,
        "source_disjoint_evaluation": False,
        "group_disjoint_qa_partitions": True,
        "policy_review": "pending",
        "checks": {
            "source_checksums": "pass", "source_offsets": "pass",
            "qa_evidence_references": "pass", "unique_questions": "pass",
            "rule_scenarios_labelled": "pass",
        },
    }
    artifacts = [
        path for path in directory.rglob("*")
        if path.is_file() and path.name not in {"manifest.json", "quality.json"}
        and path.suffix in {".jsonl", ".txt", ".json"} and "raw" not in path.relative_to(directory).parts
    ]
    manifest["artifact_sha256"] = {
        str(path.relative_to(directory)): file_hash(path) for path in sorted(artifacts)
    }
    write_json(directory / "manifest.json", manifest)
    return manifest


def check(directory: Path) -> dict:
    """Validate all output records and every generated rule scenario, not just a sample."""
    manifest = read_json(directory / "manifest.json")
    for source in read_json(directory / "sources.json"):
        if file_hash(directory / source["snapshot"]) != source["sha256"]:
            raise ValueError(f"Raw source checksum mismatch: {source['id']}")
    for name, expected in manifest["artifact_sha256"].items():
        if file_hash(directory / name) != expected:
            raise ValueError(f"Generated file checksum mismatch: {name}")
    corpus_ids, source_ids = set(), {item["id"] for item in read_json(directory / "sources.json")}
    faq_records = {}
    for item in read_lines(directory / "corpus.jsonl"):
        if item["id"] in corpus_ids or not item["text"] or set(item["source_ids"]) - source_ids:
            raise ValueError("Invalid corpus record or provenance")
        corpus_ids.add(item["id"])
        if item["record_type"] == "official_faq":
            faq_records[item["id"]] = item
    for relation in read_lines(directory / "relations.jsonl"):
        if relation["from"] not in corpus_ids or relation["to"] not in corpus_ids:
            raise ValueError("Broken corpus relation")
    train_ids = {item["id"] for item in read_lines(directory / "structured/train_routes.jsonl")}
    service_count = 0
    for item in read_lines(directory / "structured/dated_services.jsonl"):
        if item["train_id"] not in train_ids:
            raise ValueError("Broken dated service reference")
        service_count += 1
    groups, qa_ids, questions = {}, set(), set()
    counts, simulated, compositions = Counter(), 0, 0
    for split in ["train", "dev", "test"]:
        for item in read_lines(directory / f"qa/{split}.jsonl"):
            if item["split"] != split or item["id"] in qa_ids:
                raise ValueError("Invalid QA partition or duplicate id")
            question_hash = digest("".join(item["question"].split()).encode("utf-8"))
            if question_hash in questions:
                raise ValueError("Repeated generated question")
            questions.add(question_hash)
            qa_ids.add(item["id"])
            if not item["evidence_ids"] or set(item["evidence_ids"]) - corpus_ids:
                raise ValueError("Missing QA evidence")
            previous = groups.setdefault(item["group_id"], split)
            if previous != split:
                raise ValueError("Scenario group crosses QA partitions")
            if item["origin"] == "rule_simulation":
                simulated += 1
                params = item["parameters"]
                if item["task_type"] == "child_ticket_rule_simulation":
                    expected = child_ticket_counts(params["age_on_travel_date"], params["ticketed_adults"],
                                                   params["children_same_age"], params["separate_seats_for_all"])
                    if expected != params["expected_counts"]:
                        raise ValueError("Incorrect child rule result")
                elif item["task_type"] == "baggage_rule_simulation":
                    expected = luggage_limits(params["passenger"], params["emu"], params["total_kg"],
                                              params["heaviest_piece_kg"], params["largest_piece_dimension_sum_cm"])
                    if expected != params["expected_limits"]:
                        raise ValueError("Incorrect baggage rule result")
                else:
                    raise ValueError("Unrecognized rule simulation")
            elif item["origin"] == "source_composition":
                compositions += 1
                selected = [faq_records[record_id] for record_id in item["evidence_ids"]]
                if len(selected) not in {2, 3} or len({row["scope"] for row in selected}) != 1:
                    raise ValueError("FAQ composition mixes scopes or has an invalid size")
                if len({row["category"] for row in selected}) != 1:
                    raise ValueError("FAQ composition mixes unrelated categories")
                expected_answer = "\n\n".join(
                    f"问题{index + 1}：{row['question']}\n来源中的回答：{row['answer']}"
                    for index, row in enumerate(selected)
                )
                if item["answer"] != expected_answer:
                    raise ValueError("Composed answer does not match its actual sources")
            counts[split] += 1
    customer_ids = {item["id"] for item in read_lines(directory / "customer_service/corpus.jsonl")}
    customer_manifest = read_json(directory / "customer_service/manifest.json")
    for source in read_json(directory / "customer_service/sources.json"):
        if file_hash(directory / "customer_service" / source["snapshot"]) != source["sha256"]:
            raise ValueError("Customer-service source copy differs from the raw source")
    for name, expected in customer_manifest["artifact_sha256"].items():
        if file_hash(directory / "customer_service" / name) != expected:
            raise ValueError(f"Customer-service file checksum mismatch: {name}")
    customer_counts = Counter()
    customer_question_ids = set()
    for split in ["train", "dev", "test"]:
        for item in read_lines(directory / f"customer_service/qa/{split}.jsonl"):
            if (set(item["evidence_ids"]) - customer_ids or item["id"] not in qa_ids
                    or item["id"] in customer_question_ids or item["split"] != split):
                raise ValueError("Historical or out-of-scope source leaked into the customer-service view")
            customer_question_ids.add(item["id"])
            customer_counts[split] += 1
    if dict(customer_counts) != manifest["customer_service_qa_partitions"]:
        raise ValueError("Customer-service QA counts differ from manifest")
    if dict(counts) != manifest["qa_partitions"] or len(corpus_ids) != manifest["counts"]["distinct_factual_corpus_records"]:
        raise ValueError("Exported row counts differ from manifest")
    if service_count != manifest["counts"]["dated_service_records"]:
        raise ValueError("Dated service count differs from manifest")
    result = {
        "check": "pass", "all_factual_records_checked": len(corpus_ids),
        "all_dated_service_rows_checked": service_count, "all_qa_checked": len(qa_ids),
        "all_rule_scenarios_checked": simulated, "qa_partition_counts": dict(counts),
        "all_source_compositions_checked": compositions,
        "customer_service_qa_checked": sum(customer_counts.values()),
        "historical_train_rows_in_customer_service": 0,
        "scope": "data_integrity_and_declared_rule_execution_not_expert_policy_approval",
    }
    write_json(directory / "quality.json", result)
    return result


def package(directory: Path, component="customer") -> Path:
    """Default delivery excludes historical trains and archived policy versions."""
    check(directory)
    if component == "customer":
        source_directory = directory / "customer_service"
        name = "railway-customer-service-v1"
    else:
        source_directory, name = directory, directory.name
    target = directory.parent / (name + ".zip")
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(source_directory.rglob("*")):
            if path.is_file() and not path.name.startswith(".") and path.suffix != ".part":
                archive.write(path, str(Path(name) / path.relative_to(source_directory)))
    target.with_suffix(".zip.sha256").write_text(
        file_hash(target) + "  " + target.name + "\n", encoding="ascii"
    )
    return target


def main() -> int:
    """Provide explicit build/check/package commands with actual count summaries."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build", "check", "package"])
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--minimum-qa", type=int, default=100000)
    parser.add_argument("--component", choices=["customer", "all"], default="customer")
    args = parser.parse_args()
    directory = args.output.resolve()
    try:
        if args.command == "build":
            manifest = build(directory, args.minimum_qa)
            result = {"check": "pass", "counts": manifest["counts"],
                      "qa_partitions": manifest["qa_partitions"], "train_snapshot": manifest["train_snapshot"]}
        elif args.command == "check":
            result = check(directory)
        else:
            result = {"archive": str(package(directory, args.component))}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"check": "fail", "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
