"""Compile the full customer dataset into the existing checked release workflow."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from pathlib import Path

from kb_core import identifier, load, load_lines, sha
from railway_large_sources import rendered_js_text

DATASET = Path("datasets/railway-customer-service-v1")
CORPUS_FORMAT = "customer-corpus-v1"
COUNTS = {"official_faq": "official_faq", "policy_passage": "declared_2026_rule_articles",
          "station": "station_records"}
RULE_DOCUMENT = "documents/current-rules.txt"
ARTICLE = re.compile(r"第[一二三四五六七八九十百零〇两0-9]+条")
ARTICLE_REF = re.compile(r"本规程" + ARTICLE.pattern + r"(?:(?:、|和|及)" + ARTICLE.pattern + r")*")


def customer_inputs(root: Path) -> tuple[dict, list[dict], dict]:
    """Check origin files and fingerprint only release inputs, excluding QA files."""
    root = root.resolve()
    directory = root / DATASET
    manifest = load(directory / "manifest.json")
    if manifest["profile"] != "customer_service_only" or manifest["historical_train_rows"] != 0:
        raise ValueError("Expected the customer-service corpus without historical trains")
    date.fromisoformat(manifest["as_of"])
    hashes = {str(DATASET / "manifest.json"): sha((directory / "manifest.json").read_bytes())}
    for name in ("corpus.jsonl", "sources.json", RULE_DOCUMENT):
        actual = sha((directory / name).read_bytes())
        if actual != manifest["artifact_sha256"][name]:
            raise ValueError(f"Customer dataset checksum mismatch: {name}")
        hashes[str(DATASET / name)] = actual

    sources = []
    for source in load(directory / "sources.json"):
        source_id = identifier(source["id"])
        snapshot = directory / source["snapshot"]
        if not snapshot.resolve().is_relative_to(directory.resolve()):
            raise ValueError(f"Source snapshot outside dataset: {source_id}")
        if sha(snapshot.read_bytes()) != source["sha256"]:
            raise ValueError(f"Customer source checksum mismatch: {source_id}")
        path = str(snapshot.relative_to(root))
        hashes[path] = source["sha256"]
        sources.append({**source, "source_id": source_id, "snapshot": path,
                        "release_file": f"sources/{source_id}{snapshot.suffix}"})
    source_count = manifest["raw_source_files"]
    if len(sources) != source_count or len({source["source_id"] for source in sources}) != source_count:
        raise ValueError("Customer source count or identity differs from manifest")
    return manifest, sources, hashes


def compile_customer_bundle(root: Path) -> dict:
    """Keep stable dataset IDs and resolve only literal within-document references."""
    manifest, sources, hashes = customer_inputs(root)
    directory = root / DATASET
    records = {}
    articles = {}
    document = (directory / RULE_DOCUMENT).read_text(encoding="utf-8")
    policy_source = next(source for source in sources if source["source_id"] == "current-rules")
    raw_policy = (root / policy_source["snapshot"]).read_text(encoding="utf-8-sig")
    if document.rstrip("\n") != rendered_js_text(raw_policy):
        raise ValueError("Normalized policy document differs from its source snapshot")
    for record in load_lines(directory / "corpus.jsonl"):
        key = identifier(record["id"])
        if key in records:
            raise ValueError(f"Duplicate customer evidence: {key}")
        records[key] = record
        if record["record_type"] == "policy_passage":
            label = ARTICLE.match(record["text"])
            if (record["source_id"] != "current-rules" or not label or
                document[record["char_start"]:record["char_end"]] != record["text"]):
                raise ValueError(f"Policy passage cannot be located in the source document: {key}")
            record["article"] = label[0]
            anchor = (record["source_id"], label[0])
            if anchor in articles:
                raise ValueError(f"Duplicate policy article: {label[0]}")
            articles[anchor] = key

    for key in articles.values():
        record = records[key]
        references = {}
        for match in ARTICLE_REF.finditer(record["text"]):
            for label in ARTICLE.findall(match[0]):
                target = articles.get((record["source_id"], label))
                if target is None:
                    raise ValueError(f"Unresolved policy citation in {key}: {label}")
                if target != key:
                    references.setdefault(target, match[0])
        record["references"] = [
            {"target": target, "anchor": anchor} for target, anchor in references.items()
        ]

    counts = {kind: manifest[field] for kind, field in COUNTS.items()}
    if sum(counts.values()) != manifest["factual_records"]:
        raise ValueError("Customer evidence count differs from manifest")
    bundle = {
        "format": CORPUS_FORMAT, "dataset_id": manifest["dataset_id"], "as_of": manifest["as_of"],
        "sources": sources, "records": records, "record_counts": counts, "input_hashes": hashes,
    }
    validate_customer_bundle(bundle)
    return bundle


def validate_customer_bundle(bundle: dict):
    """Check evidence metadata, FAQ locators and same-version expansion links."""
    sources = {item["source_id"]: item for item in bundle["sources"]}
    records = bundle["records"]
    if Counter(item["record_type"] for item in records.values()) != bundle["record_counts"]:
        raise ValueError("Customer record counts differ from manifest")
    for key, record in records.items():
        if (key != record["id"] or not record["text"].strip() or not record["source_ids"] or
            set(record["source_ids"]) - sources.keys()):
            raise ValueError(f"Missing customer evidence or provenance: {key}")
        if record["record_type"] == "official_faq":
            references = {"faq-" + ref["page_id"]: ref for ref in record["sources"]}
            if (references.keys() != set(record["source_ids"]) or
                sha(record["text"].encode("utf-8")) != record["answer_sha256"] or
                any(ref["source_sha256"] != sources[source_id]["sha256"]
                    for source_id, ref in references.items())):
                raise ValueError(f"FAQ source version mismatch: {key}")
        for reference in record.get("references", []):
            target = records.get(reference["target"])
            if (not target or not reference["anchor"] or
                target["source_ids"] != record["source_ids"] or
                target.get("article") not in ARTICLE.findall(reference["anchor"]) or
                reference["anchor"] not in record["text"]):
                raise ValueError(f"Invalid policy citation: {key}")
