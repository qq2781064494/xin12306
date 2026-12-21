"""Publish verified demonstration snapshots and retrieve original passages across documents."""

from __future__ import annotations

import tempfile
from pathlib import Path
from uuid import uuid4

from kb_core import encode, load, now, sha, write
from kb_document_icm import checked_document
from kb_documents import file_digest
from kb_retrieval import BM25Index
from kb_sag2 import AlgorithmEvidenceJudge, SAG2Search


def materialize(documents):
    """Concept titles and aliases are lookup aids. Each result is still an original block."""
    records = {}
    for document in documents.values():
        source = document["source"]
        concepts = document["concepts"]
        prefix = source["id"] + "-"
        for block_id, block in document["blocks"].items():
            key = prefix + block_id
            records[key] = {
                **block, "id": key, "source": source, "run_id": document["run_id"],
                "concepts": [], "references": [], "terms": [],
            }
        for note_id, concept in concepts.items():
            # Same-concept evidence and related notes provide optional, checked navigation edges.
            targets = {}
            for related in [note_id, *concept["related"]]:
                for cite in concepts[related]["evidence"]:
                    targets[prefix + cite["block"]] = related
            for cite in concept["evidence"]:
                record = records[prefix + cite["block"]]
                record["concepts"].append({
                    "id": note_id, "title": concept["title"], "boundary": concept["boundary"],
                    "quote": cite["quote"],
                })
                record["terms"].extend([concept["title"], *concept["aliases"]])
                for target, related in targets.items():
                    if target != record["id"]:
                        record["references"].append({
                            "via": "concept_ref", "target": target, "anchor": f"{note_id}->{related}",
                        })
    return records


def snapshot(store, release_id=None):
    """Resolve the channel once so a concurrent publish cannot mix original and index versions."""
    release = store.db.execute("""
        SELECT * FROM releases WHERE (? IS NULL OR id=?) ORDER BY seq DESC LIMIT 1
    """, (release_id, release_id)).fetchone()
    if not release:
        if release_id is not None:
            raise ValueError("Unknown document release")
        return None, {}
    folder = store.directory / "releases" / release["id"]
    if (file_digest(folder / "bundle.json") != release["bundle_hash"]
            or file_digest(folder / "index.sqlite") != release["index_hash"]):
        raise ValueError("Document release integrity check failed")
    return folder, load(folder / "bundle.json")


def publish_demo(store, run_id):
    """Replace one document inside a consistent space release. Only a committed row is visible."""
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        document = checked_document(store, run_id)
        folder = store.directory / "work" / run_id
        fingerprint = sha(encode(document))
        check = folder / "check.md"
        if not check.exists() or check.read_text(encoding="utf-8") != f"pass\n{fingerprint}\n":
            raise ValueError("Check this exact draft before publishing")
        source = document["source"]
        doc_id = source["document_id"]
        _, documents = snapshot(store)
        if doc_id in documents and documents[doc_id]["source"]["number"] > source["number"]:
            raise ValueError("A newer version is already published")
        documents[doc_id] = document
        records = materialize(documents)
        release_id = "demo-" + uuid4().hex
        releases = store.directory / "releases"
        releases.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=releases) as temp:
            # Complete the files before the SQLite transaction switches the active demo release.
            staging = Path(temp) / "snapshot"
            write(staging / "bundle.json", documents)
            BM25Index.build_documents(staging / "index.sqlite", (
                (key, " ".join(dict.fromkeys([row["title"], *row["terms"]])),
                 row["source"]["title"] + "\n" + row["text"]) for key, row in records.items()
            ), aliases={})
            bundle_hash = file_digest(staging / "bundle.json")
            index_hash = file_digest(staging / "index.sqlite")
            staging.rename(releases / release_id)
        store.db.execute("INSERT INTO releases(id,created_at,bundle_hash,index_hash) VALUES (?,?,?,?)",
                         (release_id, now(), bundle_hash, index_hash))
        store.db.execute("UPDATE documents SET published_run=? WHERE id=?", (run_id, doc_id))
        store.db.execute("UPDATE runs SET status='published_demo' WHERE id=?", (run_id,))
    return {"release_id": release_id, "channel": "demo", "documents": len(documents), "blocks": len(records)}


def search_documents(store, question, *, category=None, release_id=None, candidate_k=20, max_hops=2,
                     stop_policy="converged"):
    """Search a space with the shared SAG2 loop, taking citations only from the frozen blocks."""
    if not question.strip() or len(question) > 2000 or not 1 <= candidate_k <= 100 or not 0 <= max_hops <= 2:
        raise ValueError("Invalid question or retrieval budget")
    folder, documents = snapshot(store, release_id)
    result = {
        "question": question, "space": store.directory.name, "channel": "demo",
        "release_id": folder.name if folder else None, "policy_status": "pending_demo_only",
        "action": "refuse_unsupported", "answer": "", "missing_context": [], "missing_facts": [],
        "coverage": "unverified", "citations": [], "trace": [], "stop_reason": "no_published_documents",
        "judge": AlgorithmEvidenceJudge.version,
    }
    if not folder:
        return result
    # Limit both reference traversal and corpus-derived keywords to the caller's scope.
    records = materialize({key: doc for key, doc in documents.items()
                           if category is None or doc["source"]["category"] == category})
    allowed = set(records)
    index = BM25Index(folder / "index.sqlite", aliases={})
    try:
        hits = index.search(question, allowed, min(20, candidate_k))
        if not hits:
            return {**result, "stop_reason": "no_matching_evidence"}
        engine = SAG2Search(index, records, allowed, AlgorithmEvidenceJudge(), diversify=False)
        selected, trace, usage = engine.run(
            question, question, hits, allowed, candidate_k=candidate_k, max_hops=max_hops,
            stop_policy=stop_policy,
        )
    finally:
        index.close()
    for hit in selected:
        block = records[hit["id"]]
        source = block["source"]
        result["citations"].append({
            "evidence_id": hit["id"], "document_id": source["document_id"], "version_id": source["id"],
            "document_title": source["title"], "filename": source["filename"], "version": source["number"],
            "title": block["title"], "category": source["category"], "tags": source["tags"],
            "concepts": block["concepts"], "via": hit["via"], "parent": hit.get("parent"),
            "bridge_term": hit.get("bridge_term"), "anchor": hit.get("anchor"),
            "sources": [{"source_id": source["id"], "source_sha256": source["digest"],
                         "url": source["source_url"], "locator": block["locator"], "quote": block["text"]}],
        })
    return {**result, **usage, "trace": trace, "action": "evidence_only", "stop_reason": "coverage_unverified"}
