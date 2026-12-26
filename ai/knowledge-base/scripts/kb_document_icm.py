"""Build an editable, source-bound ICM workspace for a single document revision."""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

from check_knowledge import read_note
from collect_official_faq import DatasetFAQParser
from kb_core import encode, identifier, load, now, section, sha, write
from kb_parsers import DEFAULT_OPTIONS, PARSER_VERSION, decode_text, parse_document, parser_environment
from kb_rule_curation import generate_notes, pieces


def legacy_extract(item):
    """Each adapter returns literal evidence with an original location. Parsing is retryable."""
    raw = Path(item["raw_path"]).read_bytes()
    if sha(raw) != item["digest"]:
        raise ValueError("Original file changed")
    text = decode_text(raw)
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


def extraction(store, item, options=None):
    """Cache a checked parser snapshot. Later note checks compare hashes rather than rerunning OCR."""
    options = {**DEFAULT_OPTIONS, **(options or {})}
    engines = parser_environment()
    identity = sha(encode({"source": item["digest"], "title": item["title"],
                          "parser": PARSER_VERSION, "options": options, "engines": engines}))
    directory = store.directory / "extractions"
    directory.mkdir(exist_ok=True)
    destination = directory / identity
    if not destination.is_dir():
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            folder = Path(temp) / "snapshot"
            folder.mkdir()
            if item["file_type"] in {"md", "html"}:
                blocks, warnings = legacy_extract(item), []
            else:
                blocks, warnings = parse_document(item, folder, options)
            # Citation units retain the governing lead-in separately from each list item.
            spans = {}
            for block_id, block in blocks.items():
                for i, (quote, lead, start, end) in enumerate(pieces(block["text"]), 1):
                    spans[f"{block_id}.{i}"] = {"block": block_id, "start": start, "end": end,
                                              "quote": quote, "lead": lead}
            write(folder / "blocks.json", blocks)
            write(folder / "spans.json", spans)
            write(folder / "manifest.json", {
                "id": identity, "source_hash": item["digest"], "parser": PARSER_VERSION,
                "options": options, "engines": engines, "warnings": warnings, "created_at": now(),
                "blocks_hash": sha((folder / "blocks.json").read_bytes()),
                "spans_hash": sha((folder / "spans.json").read_bytes()),
                "converted_hash": sha((folder / "source.pptx").read_bytes())
                    if (folder / "source.pptx").exists() else None,
            })
            try:
                folder.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise
    manifest = load(destination / "manifest.json")
    if manifest["source_hash"] != item["digest"] or manifest["blocks_hash"] != sha(
        (destination / "blocks.json").read_bytes()
    ):
        raise ValueError("解析快照校验失败")
    return identity, load(destination / "blocks.json"), manifest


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


def prepare(store, version_id, *, options=None, document_ids=None):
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
        if sha(Path(item["raw_path"]).read_bytes()) != item["digest"]:
            raise ValueError("Original file changed")
        extraction_id, blocks, manifest = extraction(store, item, options)
        write(folder / "extraction.json", manifest)
        shutil.copyfile(store.directory / "extractions" / extraction_id / "spans.json", folder / "spans.json")
        write(folder / "source.json", describe(item))
        write(folder / "blocks.json", blocks)
        # Reclassifying the published file can reuse its curated notes. New bytes start fresh.
        previous = store.directory / "work" / (item["published_run"] or "none")
        previous_blocks = previous / "blocks.json"
        if (item["published_version"] == version_id and item["draft_run"] is None
                and previous_blocks.is_file() and load(previous_blocks) == blocks):
            previous = store.directory / "work" / item["published_run"]
            concepts = read_concepts(previous, blocks)
            for key in concepts:
                shutil.copyfile(previous / "concepts" / f"{key}.md", notes / f"{key}.md")
        else:
            concepts = generate_notes(notes, blocks)
            # Import here to keep the publication validator independent at module load time.
            from kb_document_search import suggest_cross_document_links
            suggest_cross_document_links(store, item, notes, concepts, document_ids=document_ids)
        write_catalog(folder, item, concepts)
        with store.db:
            store.db.execute("UPDATE runs SET status='draft' WHERE id=?", (run_id,))
        return {"run_id": run_id, "draft": str(folder), "blocks": len(blocks), "status": "draft",
                "extraction_id": extraction_id, "warnings": manifest["warnings"], "concepts": len(concepts)}
    except Exception as error:
        with store.db:
            store.db.execute("UPDATE runs SET status='failed',error=? WHERE id=?", (str(error), run_id))
        raise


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
        terms = meta.get("keywords", [])
        if not isinstance(terms, list) or not all(isinstance(t, str) and t.strip() for t in terms):
            raise ValueError(f"Invalid keywords: {key}")
        concepts[key]["keywords"] = terms
        external = meta.get("external_related", [])
        if not isinstance(external, list) or any(
            not isinstance(target, dict) or not isinstance(target.get("version_id"), str)
            or not isinstance(target.get("block"), str) for target in external
        ):
            raise ValueError(f"Invalid external relation: {key}")
        concepts[key]["external_related"] = external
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
    if sha(Path(item["raw_path"]).read_bytes()) != item["digest"]:
        raise ValueError("Original file changed")
    extraction_id = None
    if (folder / "extraction.json").is_file():
        saved = load(folder / "extraction.json")
        extraction_id = saved["id"]
        directory = store.directory / "extractions" / identifier(saved["id"])
        manifest = load(directory / "manifest.json")
        if (saved != manifest or saved["source_hash"] != item["digest"]
                or saved["blocks_hash"] != sha((directory / "blocks.json").read_bytes())):
            raise ValueError("解析快照已改变")
        if saved.get("spans_hash") and saved["spans_hash"] != sha((directory / "spans.json").read_bytes()):
            raise ValueError("引证单元快照已改变")
        blocks = load(directory / "blocks.json")
    else:
        # Older drafts are still checked using their original extractor.
        blocks = legacy_extract(item)
    if blocks != load(folder / "blocks.json"):
        raise ValueError("Extracted blocks differ from original")
    concepts = read_concepts(folder, blocks)
    external = [target for note in concepts.values() for target in note["external_related"]]
    if external:
        from kb_document_search import snapshot
        _, published = snapshot(store)
        targets = {(doc["source"]["id"], block) for doc in published.values()
                   if doc["source"]["document_id"] != item["document_id"] for block in doc["blocks"]}
        if any((target["version_id"], target["block"]) not in targets for target in external):
            raise ValueError("跨文档关联目标已变更，请重新确认版本和原文块")
    return {"source": describe(item), "blocks": blocks, "concepts": concepts, "run_id": run_id,
            "extraction_id": extraction_id}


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
