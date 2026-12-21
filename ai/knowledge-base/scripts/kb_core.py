"""Shared file, schema and provenance helpers for the ICM runtime."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from check_knowledge import read_note

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_VERSION = "icm-sag-rules-1"


def sha(content: bytes) -> str:
    """Hash content rather than modification times."""
    return hashlib.sha256(content).hexdigest()


def encode(value) -> bytes:
    """Use stable encoding for package identifiers and snapshot comparison."""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def load(path: Path):
    """Read a local JSON document as data."""
    return json.loads(path.read_text(encoding="utf-8"))


def load_lines(path: Path) -> list[dict]:
    """Load generated evidence records without evaluation labels."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write(path: Path, value):
    """Write generated artifacts only into explicitly supplied stage locations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def now() -> str:
    """Use the user's timezone in operational timestamps."""
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def identifier(value: str) -> str:
    """Keep caller-provided release and workflow names inside their directories."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value):
        raise ValueError("Invalid workflow or release identifier")
    return value


def section(body: str, heading: str) -> str:
    """Retain the complete section instead of truncating exception clauses."""
    match = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    return match[1].strip() if match else ""


def input_hashes(root: Path) -> dict[str, str]:
    """Exclude evaluation labels: they never become retrieval inputs."""
    root = root.resolve()
    paths = [
        root / "data/sources.json",
        root / "data/annotations.json",
        root / "data/processed/official_faq.jsonl",
        root / "data/processed/evidence_chunks.jsonl",
        root / "retrieval/task-contracts.json",
        *sorted((root / "knowledge").glob("K-*.md")),
    ]
    registry = load(root / "data/sources.json")
    for source in registry["sources"]:
        path = (root / source["snapshot"]).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError("Source snapshot outside workspace")
        if sha(path.read_bytes()) != source["sha256"]:
            raise ValueError(f"Changed source snapshot: {source['source_id']}")
        paths.append(path)
    return {str(path.relative_to(root)): sha(path.read_bytes()) for path in sorted(paths)}


def compile_bundle(root: Path) -> dict:
    """Compile editable concepts and source FAQ records into one checked package."""
    root = root.resolve()
    registry = load(root / "data/sources.json")
    faqs = {item["id"]: item for item in load_lines(root / "data/processed/official_faq.jsonl")}
    notes = {}
    for path in sorted((root / "knowledge").glob("K-*.md")):
        meta, body = read_note(path)
        notes[meta["id"]] = {
            **meta, "kind": "concept", "body": body,
            "title": next(line[2:] for line in body.splitlines() if line.startswith("# ")),
            "summary": section(body, "结论"),
            "boundaries": section(body, "适用边界"),
            "open_claims": section(body, "待核实事项"),
            "file": str(path.relative_to(root)),
            "file_sha256": sha(path.read_bytes()),
        }
    # FAQ cards are generated products. Editable concept notes remain untouched.
    for faq in faqs.values():
        notes[faq["id"]] = {
            "id": faq["id"], "kind": "source", "type": "source",
            "title": faq["question"], "body": faq["answer"], "summary": faq["answer"],
            "boundaries": "仅代表该来源快照；适用时间及特殊情形需另行核实。",
            "open_claims": "政策业务审核尚未完成。",
            "scope": faq["scope"], "status": faq["status"],
            "provides": [], "facts": [], "expansion_terms": [],
            "evidence": [{"faq_id": faq["id"], "quote": faq["answer"]}],
            "relations": [], "effective_from": None, "effective_to": None,
            "file_sha256": faq["answer_sha256"],
        }
    for edge in load(root / "data/annotations.json")["links"]:
        notes[edge["from"]]["relations"].append({"type": edge["relation"], "target": edge["to"]})
    bundle = {
        "runtime_version": RUNTIME_VERSION,
        "as_of": registry["as_of"],
        "sources": registry["sources"],
        "faqs": faqs,
        "notes": notes,
        "contracts": load(root / "retrieval/task-contracts.json")["contracts"],
        "input_hashes": input_hashes(root),
    }
    validate_bundle(bundle)
    return bundle


def validate_bundle(bundle: dict):
    """Validate source support, executable facts and complete task definitions."""
    notes, faqs = bundle["notes"], bundle["faqs"]
    contract_ids = set()
    for note_id, note in notes.items():
        if note_id != note["id"] or note["scope"] != "ordinary_domestic_rail":
            raise ValueError(f"Invalid note identity or scope: {note_id}")
        if not note["evidence"]:
            raise ValueError(f"Missing evidence: {note_id}")
        for evidence in note["evidence"]:
            if not evidence["quote"] or evidence["quote"] not in faqs[evidence["faq_id"]]["answer"]:
                raise ValueError(f"Unsupported quote: {note_id}")
        for edge in note.get("relations", []):
            if edge["target"] not in notes:
                raise ValueError(f"Broken relation: {note_id}")
        for fact in note.get("facts", []):
            if fact["key"] not in note["provides"] or not fact.get("text"):
                raise ValueError(f"Invalid fact binding: {note_id}")
            if not fact.get("quote") or fact["quote"] not in faqs[fact["faq_id"]]["answer"]:
                raise ValueError(f"Unsupported fact quote: {note_id}")
            if fact["faq_id"] not in {item["faq_id"] for item in note["evidence"]}:
                raise ValueError(f"Fact outside declared sources: {note_id}")
            if any(type(value) is not bool for value in fact.get("when", {}).values()):
                raise ValueError(f"Fact conditions must be booleans: {note_id}")
        source_text = "\n".join(faqs[item["faq_id"]]["answer"] for item in note["evidence"])
        for term in note.get("expansion_terms", []):
            if not term or term not in source_text:
                raise ValueError(f"Expansion term absent from source: {note_id}")
    for contract in bundle["contracts"]:
        if contract["id"] in contract_ids:
            raise ValueError("Duplicate task id")
        contract_ids.add(contract["id"])
        if not contract.get("required_fact_keys") or not contract.get("match_all"):
            raise ValueError(f"Incomplete executable contract: {contract['id']}")
        if any(type(value) is not bool for value in contract.get("applicability", {}).values()):
            raise ValueError("Contract applicability must use booleans")
        for note_id in contract["eligible_note_ids"]:
            if note_id not in notes:
                raise ValueError(f"Unknown task example note: {note_id}")
        bindings = {
            fact["key"] for note in notes.values() for fact in note.get("facts", [])
        }
        if not set(contract["required_fact_keys"]).issubset(bindings):
            raise ValueError(f"Task has no executable fact binding: {contract['id']}")
