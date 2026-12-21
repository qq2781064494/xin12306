"""Build an editable, source-bound ICM workspace for a single document revision."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from uuid import uuid4

from check_knowledge import read_note
from collect_official_faq import DatasetFAQParser
from kb_core import encode, identifier, load, now, section, sha, write


def extract(item):
    """Each adapter returns literal evidence with an original location. Parsing is retryable."""
    raw = Path(item["raw_path"]).read_bytes()
    if sha(raw) != item["digest"]:
        raise ValueError("Original file changed")
    text = raw.decode("utf-8-sig")
    blocks = {}
    if item["file_type"] == "html":
        parser = DatasetFAQParser()
        parser.feed(text)
        parser.close()
        for number, question, answer, line in parser.records:
            blocks[f"b{len(blocks) + 1}"] = {
                "title": question, "text": answer, "locator": {"question": number, "html_line": line},
            }
    elif item["file_type"] == "md":
        # Headings start sections, with positions measured in decoded source lines.
        lines = text.splitlines(keepends=True)
        start, heading, fence = 0, item["title"], ""
        for position, line in enumerate([*lines, "# EOF"]):
            marker = re.match(r"^ {0,3}((?:\x60{3,}|~{3,}))", line)
            if marker:
                if not fence:
                    fence = marker[1]
                elif marker[1].startswith(fence):
                    fence = ""
            match = re.match(r"^ {0,3}#{1,6}\s+(.+)", line)
            if position < len(lines) and (not match or fence):
                continue
            body = "".join(lines[start:position])
            if body.strip():
                blocks[f"b{len(blocks) + 1}"] = {
                    "title": heading, "text": body, "locator": {"line_start": start + 1, "line_end": position},
                }
            if match:
                heading = match[1].strip()
            start = position + 1
    if not blocks:
        raise ValueError("No usable Markdown section or numbered FAQ found in the original")
    return blocks


def describe(item):
    """Only source identity and confirmed metadata belong to a curation run."""
    return {key: item[key] for key in (
        "document_id", "id", "number", "filename", "digest", "file_type", "title",
        "kind", "category_id", "category", "tags", "source_url",
    )}


def write_catalog(folder, source, concepts):
    """Refresh the route into the actual notes after a curator splits or combines topics."""
    lines = [f"# {source['title']}", "", f"原件版本 {source['id']}，分类 {source['category']}。", ""]
    for key, note in concepts.items():
        block_ids = ", ".join(cite["block"] for cite in note["evidence"])
        lines.append(f"- [{note['title']}](concepts/{key}.md) · {block_ids}")
    (folder / "_index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare(store, version_id):
    """Allocate a fresh draft on every attempt so earlier human edits remain available."""
    item = store.version(version_id)
    if not item["category_id"]:
        raise ValueError("Select a document category before preparing knowledge")
    if not store.can_extract(item):
        raise ValueError("Original saved; waiting for format confirmation or a compatible parser")
    run_id = uuid4().hex
    folder = store.directory / "work" / run_id
    notes = folder / "concepts"
    notes.mkdir(parents=True)
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        item = store.version(version_id)
        store.db.execute("INSERT INTO runs VALUES (?,?,?,'preparing',NULL)", (run_id, version_id, now()))
        store.db.execute("UPDATE versions SET draft_run=? WHERE id=?", (run_id, version_id))
    try:
        blocks = extract(item)
        write(folder / "source.json", describe(item))
        write(folder / "blocks.json", blocks)
        # Reclassifying the published file can reuse its curated notes. New bytes start fresh.
        if item["published_version"] == version_id and item["draft_run"] is None:
            previous = store.directory / "work" / item["published_run"]
            concepts = read_concepts(previous, blocks)
            for key in concepts:
                shutil.copyfile(previous / "concepts" / f"{key}.md", notes / f"{key}.md")
        else:
            concepts = initial_concepts(notes, blocks)
        write_catalog(folder, item, concepts)
        with store.db:
            store.db.execute("UPDATE runs SET status='draft' WHERE id=?", (run_id,))
        return {"run_id": run_id, "draft": str(folder), "blocks": len(blocks), "status": "draft"}
    except (ValueError, OSError) as error:
        with store.db:
            store.db.execute("UPDATE runs SET status='failed',error=? WHERE id=?", (str(error), run_id))
        raise


def initial_concepts(notes, blocks):
    """Seed one extract per original section. People or agents can then split and link concepts."""
    concepts = {}
    for key, block in blocks.items():
        meta = {
            "id": key, "title": block["title"], "aliases": [], "related": [],
            "evidence": [{"block": key, "quote": block["text"].strip()}],
        }
        body = f"# {block['title']}\n\n## 结论\n\n## 适用边界\n\n## 待核实事项\n"
        (notes / f"{key}.md").write_text(
            "---\n" + encode(meta).decode() + "---\n" + body, encoding="utf-8",
        )
        concepts[key] = meta
    return concepts


def read_concepts(folder, blocks):
    """Validate the curator's work against the regenerated original, including every quote."""
    concepts = {}
    for path in sorted((folder / "concepts").glob("*.md")):
        if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError("Concept outside the current draft")
        meta, body = read_note(path)
        key = identifier(path.stem)
        if not isinstance(meta, dict) or meta.get("id") != key:
            raise ValueError(f"Invalid concept identity: {path.name}")
        if not isinstance(meta.get("title"), str) or not meta["title"].strip():
            raise ValueError(f"Missing concept title: {key}")
        for field in ("aliases", "related"):
            values = meta.get(field)
            if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
                raise ValueError(f"Invalid {field}: {key}")
        evidence = meta.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError(f"Missing source for {key}")
        for cite in evidence:
            if not isinstance(cite, dict) or not isinstance(cite.get("block"), str):
                raise ValueError(f"Invalid source for {key}")
            quote = cite.get("quote")
            source = blocks.get(cite["block"])
            if not source or not isinstance(quote, str) or not quote.strip() or quote not in source["text"]:
                raise ValueError(f"Quote does not match original block: {key}")
        # Only navigation fields and literal evidence enter the demo. Open claims stay in work/.
        concepts[key] = {field: meta[field] for field in ("title", "aliases", "related", "evidence")}
        concepts[key]["boundary"] = section(body, "适用边界")
    covered = {cite["block"] for note in concepts.values() for cite in note["evidence"]}
    if set(blocks) - covered:
        raise ValueError("Some original blocks have no reviewed navigation note")
    for key, note in concepts.items():
        if key in note["related"] or set(note["related"]) - concepts.keys():
            raise ValueError(f"Broken concept reference: {key}")
    return concepts


def checked_document(store, run_id):
    """Only the current draft of a version can be submitted to the demo channel."""
    folder = store.directory / "work" / identifier(run_id)
    row = store.db.execute("SELECT version_id,status FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row or row["status"] != "draft":
        raise ValueError("Expected a prepared document draft")
    item = store.version(row["version_id"])
    if item["draft_run"] != run_id or describe(item) != load(folder / "source.json"):
        raise ValueError("Outdated draft or document metadata changed")
    blocks = extract(item)
    if blocks != load(folder / "blocks.json"):
        raise ValueError("Extracted blocks differ from original")
    concepts = read_concepts(folder, blocks)
    return {"source": describe(item), "blocks": blocks, "concepts": concepts, "run_id": run_id}


def check_draft(store, run_id):
    """Require the same reviewed content at publication, even if notes were edited manually."""
    folder = store.directory / "work" / identifier(run_id)
    if not store.db.execute("SELECT 1 FROM runs WHERE id=? AND status='draft'", (run_id,)).fetchone():
        raise ValueError("Only a prepared draft can be checked")
    try:
        document = checked_document(store, run_id)
    except (ValueError, OSError) as error:
        if folder.is_dir():
            (folder / "check.md").write_text(f"fail: {error}\n", encoding="utf-8")
        raise
    write_catalog(folder, document["source"], document["concepts"])
    fingerprint = sha(encode(document))
    (folder / "check.md").write_text(f"pass\n{fingerprint}\n", encoding="utf-8")
    return {"check": "pass", "run_id": run_id, "document_sha256": fingerprint,
            "blocks": len(document["blocks"]), "concepts": len(document["concepts"])}
