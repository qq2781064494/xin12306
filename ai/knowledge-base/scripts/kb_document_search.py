"""Publish verified demonstration snapshots and retrieve original passages across documents."""

from __future__ import annotations

import tempfile
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from check_knowledge import read_note
from kb_core import encode, load, now, sha, write
from kb_document_icm import checked_document
from kb_documents import file_digest
from kb_retrieval import BM25Index
from kb_lexical import lexical_terms
from kb_sag2 import AlgorithmEvidenceJudge, SAG2Search
from kb_keywords import SAG2KeywordExpander
from kb_document_runtime import DOCUMENT_CACHE, restrict_scope, write_statistics

# 区分调用者尚未选版与已确认空间没有发布，防止授权后又读取新版本。
UNSELECTED_RELEASE = object()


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
                "extraction_id": document.get("extraction_id"),
                "concepts": [], "references": [], "terms": [],
            }
        for note_id, concept in concepts.items():
            # Same-concept evidence and related notes provide optional, checked navigation edges.
            targets = {}
            for related in [note_id, *concept["related"]]:
                for cite in concepts[related]["evidence"]:
                    targets[prefix + cite["block"]] = related
            # Cross-document edges name a frozen version and block, never a mutable title.
            for target in concept.get("external_related", []):
                targets[target["version_id"] + "-" + target["block"]] = "external"
            for cite in concept["evidence"]:
                record = records[prefix + cite["block"]]
                record["concepts"].append({
                    "id": note_id, "title": concept["title"], "boundary": concept["boundary"],
                    "quote": cite["quote"],
                })
                record["terms"].extend([concept["title"], *concept["aliases"], *concept.get("keywords", [])])
                for target, related in targets.items():
                    if target != record["id"]:
                        record["references"].append({
                            "via": "concept_ref", "target": target, "anchor": f"{note_id}->{related}",
                        })
    return records


def suggest_cross_document_links(store, item, notes, concepts, *, document_ids=None):
    """BM25 finds source-backed suggestions. They have no retrieval effect until accepted."""
    folder, documents = snapshot(store)
    if not folder:
        return
    records = materialize({key: doc for key, doc in documents.items() if key != item["document_id"]
                           and (document_ids is None or key in document_ids)})
    if not records:
        return
    index = BM25Index(folder / "index.sqlite", aliases={})
    try:
        for key, note in concepts.items():
            terms = set(note.get("keywords", []))
            hits = index.search(" ".join(note.get("keywords", [])[:6]), set(records), 3) if terms else []
            candidates = []
            for hit in hits:
                row = records[hit["id"]]
                shared = sorted(terms & set(lexical_terms(row["title"] + "\n" + row["text"])))
                if len(shared) < 2:
                    continue
                source = row["source"]
                candidates.append({"version_id": source["id"], "block": hit["id"][len(source["id"]) + 1:],
                    "document_title": source["title"], "title": row["title"],
                    "shared_terms": shared, "status": "suggested"})
            if candidates:
                note.setdefault("relation_candidates", []).extend(candidates)
                path = notes / f"{key}.md"
                _, body = read_note(path)
                path.write_text("---\n" + encode(note).decode() + "---\n" + body, encoding="utf-8")
    finally:
        index.close()


def release_row(store, release_id=None):
    """An empty channel is valid, but a missing pinned release must never fall back to latest."""
    if release_id is None:
        return store.db.execute("SELECT * FROM releases ORDER BY seq DESC LIMIT 1").fetchone()
    row = store.db.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
    if not row:
        raise ValueError("Unknown document release")
    return row


def prepare_release(store, release_id=None):
    """Resolve the channel once, including the case where nothing has been published."""
    row = release_row(store, release_id)
    return row, DOCUMENT_CACHE.get(store, row, materialize) if row else None


def snapshot(store, release_id=None):
    """Resolve the channel once so a concurrent publish cannot mix original and index versions."""
    release = release_row(store, release_id)
    if not release:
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
            # Word counts, postings and per-category IDF belong to publication, not each question.
            write_statistics(staging / "index.sqlite", records)
            bundle_hash = file_digest(staging / "bundle.json")
            index_hash = file_digest(staging / "index.sqlite")
            staging.rename(releases / release_id)
        store.db.execute("INSERT INTO releases(id,created_at,bundle_hash,index_hash) VALUES (?,?,?,?)",
                         (release_id, now(), bundle_hash, index_hash))
        store.db.execute("UPDATE documents SET published_run=? WHERE id=?", (run_id, doc_id))
        store.db.execute("UPDATE runs SET status='published_demo' WHERE id=?", (run_id,))
    return {"release_id": release_id, "channel": "demo", "documents": len(documents), "blocks": len(records)}


def search_documents(store, question, *, category=None, release_id=None, candidate_k=None, max_hops=None,
                     stop_policy=None, document_ids=None, prepared=UNSELECTED_RELEASE):
    """Search a space with the shared SAG2 loop, taking citations only from the frozen blocks."""
    from kb_config import setting
    candidate_k = setting("kb.retrieval.candidate-k", 20) if candidate_k is None else candidate_k
    max_hops = setting("kb.retrieval.max-hops", 2) if max_hops is None else max_hops
    stop_policy = setting("kb.retrieval.stop-policy", "converged") if stop_policy is None else stop_policy
    if not question.strip() or len(question) > 2000 or not 1 <= candidate_k <= 100 or not 0 <= max_hops <= 2:
        raise ValueError("Invalid question or retrieval budget")
    if prepared is UNSELECTED_RELEASE:
        _, prepared = prepare_release(store, release_id)
    elif release_id is not None:
        raise ValueError("Cannot select another release for a prepared snapshot")
    folder = prepared.folder if prepared else None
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
    scope = restrict_scope(prepared.scope(category), document_ids)
    records, allowed = scope.records, scope.allowed
    index = BM25Index(folder / "index.sqlite", aliases={}, read_only=True)
    try:
        hits = index.search(question, allowed, min(20, candidate_k))
        if not hits:
            return {**result, "stop_reason": "no_matching_evidence"}
        engine = SAG2Search(index, records, allowed, AlgorithmEvidenceJudge(), diversify=False)
        engine.keywords = SAG2KeywordExpander(index, records, allowed, statistics=scope.keywords)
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
            "run_id": block["run_id"], "extraction_id": block["extraction_id"],
            "document_title": source["title"], "filename": source["filename"], "version": source["number"],
            "title": block["title"], "category": source["category"], "tags": deepcopy(source["tags"]),
            "concepts": deepcopy(block["concepts"]), "via": hit["via"], "parent": hit.get("parent"),
            "bridge_term": hit.get("bridge_term"), "anchor": hit.get("anchor"),
            "sources": [{"source_id": source["id"], "source_sha256": source["digest"],
                         "url": source["source_url"], "locator": deepcopy(block["locator"]), "quote": block["text"]}],
        })
    return {**result, **usage, "trace": trace, "action": "evidence_only", "stop_reason": "coverage_unverified"}


def warm_search(store, release_id=None):
    """Prepare a release before serving requests, including one-time migration of old indexes."""
    row, prepared = prepare_release(store, release_id)
    if not row:
        return {'release_id': None, 'blocks': 0}
    # Source statistics no longer initialize jieba during queries; warm the question tokenizer too.
    from kb_lexical import tokenizer
    tokenizer()
    return {'release_id': row['id'], 'blocks': len(prepared.scope(None).records),
            'retained_bytes': prepared.size}
