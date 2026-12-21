#!/usr/bin/env python3
"""Validate note provenance and links without claiming policy correctness."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_note(path):
    """The frontmatter is JSON, which is also a valid YAML subset."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError(f"Missing frontmatter: {path.name}")
    frontmatter, body = text[4:].split("\n---\n", 1)
    return json.loads(frontmatter), body


def check(root: Path):
    """Check exact quotes, local edges and declared task fact coverage."""
    faqs = {
        item["id"]: item
        for item in (
            json.loads(line)
            for line in (root / "data/processed/official_faq.jsonl")
            .read_text(encoding="utf-8").splitlines()
        )
    }
    notes = {}
    for path in sorted((root / "knowledge").glob("K-*.md")):
        note, body = read_note(path)
        if note["id"] in notes or note["id"] != path.stem:
            raise ValueError(f"Invalid or duplicate note id: {path.name}")
        if note["status"] not in {"draft", "reviewed", "published", "superseded", "retired"}:
            raise ValueError(f"Unknown lifecycle state: {path.name}")
        for section in ["## 结论", "## 适用边界", "## 待核实事项"]:
            if section not in body:
                raise ValueError(f"Missing section {section}: {path.name}")
        if not note["evidence"] or not note["provides"]:
            raise ValueError(f"Missing evidence or fact keys: {path.name}")
        for evidence in note["evidence"]:
            faq = faqs[evidence["faq_id"]]
            if not evidence["quote"] or evidence["quote"] not in faq["answer"]:
                raise ValueError(f"Quote not found in source: {path.name}")
        notes[note["id"]] = note
    for note in notes.values():
        for relation in note["relations"]:
            if relation["target"] not in notes:
                raise ValueError(f"Broken note relation: {note['id']}")
    contracts = json.loads(
        (root / "retrieval/task-contracts.json").read_text(encoding="utf-8")
    )["contracts"]
    for contract in contracts:
        available = {
            key
            for note_id in contract["eligible_note_ids"]
            for key in notes[note_id]["provides"]
        }
        if not set(contract["required_fact_keys"]).issubset(available):
            raise ValueError(f"Task has an undeclared fact key: {contract['id']}")
    return {
        "check": "pass",
        "note_count": len(notes),
        "task_contract_count": len(contracts),
        "published_note_count": sum(note["status"] == "published" for note in notes.values()),
        "policy_review": "pending",
    }


if __name__ == "__main__":
    # Keep failed checks visible to callers, with a nonzero process status.
    try:
        print(json.dumps(check(ROOT), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(f"fail: {error}")
