"""Execute ICM stages, immutable releases, and trace-backed maintenance feedback."""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from datetime import date
from pathlib import Path

from check_knowledge import check as check_notes
from kb_corpus import CORPUS_FORMAT, compile_customer_bundle, customer_inputs, validate_customer_bundle
from kb_core import compile_bundle, encode, identifier, input_hashes, load, now, sha, validate_bundle, write
from kb_retrieval import BM25Index
from prepare_data import assemble


def bundle_inputs(root: Path, bundle: dict) -> dict:
    """Check the working files appropriate to the release's input format."""
    return customer_inputs(root)[2] if bundle.get("format") == CORPUS_FORMAT else input_hashes(root)


class Pipeline:
    """Each stage produces inspectable output and a pass/fail check on disk."""

    def __init__(self, root: Path, run_id: str | None = None):
        self.root = root.resolve()
        self.run_id = identifier(run_id or "run-" + uuid.uuid4().hex[:12])
        self.run = self.root / "runtime/workflows" / self.run_id

    def _stage(self, name: str, work):
        """A failed check is persisted and prevents downstream progression."""
        stage = self.run / name
        if stage.exists():
            raise ValueError(f"Stage already exists; use a new run: {name}")
        stage.mkdir(parents=True)
        try:
            result = work(stage)
            write(stage / "result.json", result)
            (stage / "check.md").write_text(
                "pass\n\n" + json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            write(self.run / "state.json", {
                "run_id": self.run_id, "completed_stage": name, "status": "pass", "at": now(),
            })
            return result
        except Exception as error:
            # Record the failed stage and rethrow; never advance after an error.
            (stage / "check.md").write_text(f"fail: {error}\n", encoding="utf-8")
            write(self.run / "state.json", {
                "run_id": self.run_id, "failed_stage": name, "status": "fail", "reason": str(error),
            })
            raise

    def _require(self, name: str) -> dict:
        """A preceding stage must have completed successfully."""
        stage = self.run / name
        check_path = stage / "check.md"
        if not check_path.exists() or check_path.read_text(encoding="utf-8").splitlines()[0] != "pass":
            raise ValueError(f"Stage must pass first: {name}")
        return load(stage / "result.json")

    def ingest(self, *, sample=False) -> dict:
        """Build data from verified raw snapshots and save the exact input hashes."""
        def work(stage):
            if not sample:
                manifest, _, hashes = customer_inputs(self.root)
                write(stage / "input-hashes.json", hashes)
                return {"format": CORPUS_FORMAT, "dataset_id": manifest["dataset_id"],
                        "record_count": manifest["factual_records"],
                        "input_fingerprint": sha(encode(hashes))}

            artifacts, summary = assemble(self.root)
            for name, content in artifacts.items():
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            hashes = input_hashes(self.root)
            write(stage / "input-hashes.json", hashes)
            return {"faq_count": summary["faq_count"], "source_count": summary["source_count"],
                    "input_fingerprint": sha(encode(hashes))}
        return self._stage("01-ingest", work)

    def curate(self) -> dict:
        """Materialize source cards and compiled concepts as reviewable products."""
        prior = self._require("01-ingest")

        def work(stage):
            if prior.get("format") == CORPUS_FORMAT:
                bundle = compile_customer_bundle(self.root)
                if prior["input_fingerprint"] != sha(encode(bundle["input_hashes"])):
                    raise ValueError("Inputs changed after ingestion; start a new workflow")
                write(stage / "bundle.json", bundle)
                return {"record_counts": bundle["record_counts"],
                        "bundle_sha256": sha(encode(bundle)), "policy_review": "pending"}

            if prior["input_fingerprint"] != sha(encode(input_hashes(self.root))):
                raise ValueError("Inputs changed after ingestion; start a new workflow")
            check_notes(self.root)
            bundle = compile_bundle(self.root)
            write(stage / "bundle.json", bundle)
            for note in bundle["notes"].values():
                metadata = {key: value for key, value in note.items() if key != "body"}
                rendered = "---\n" + encode(metadata).decode("utf-8") + "---\n" + note["body"]
                path = stage / "notes" / (note["id"] + ".md")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(rendered, encoding="utf-8")
            return {"note_count": len(bundle["notes"]),
                    "editable_concept_count": sum(note["kind"] == "concept" for note in bundle["notes"].values()),
                    "bundle_sha256": sha(encode(bundle)), "policy_review": "pending"}
        return self._stage("02-curate", work)

    def validate(self) -> dict:
        """Recheck the compiled content, source lineage and executable facts."""
        prior = self._require("02-curate")

        def work(stage):
            bundle = load(self.run / "02-curate/bundle.json")
            if prior["bundle_sha256"] != sha(encode(bundle)):
                raise ValueError("Curated bundle changed after its check")
            if bundle["input_hashes"] != bundle_inputs(self.root, bundle):
                raise ValueError("Workspace inputs changed after curation")
            if bundle.get("format") == CORPUS_FORMAT:
                validate_customer_bundle(bundle)
            else:
                validate_bundle(bundle)
            return {"bundle_sha256": prior["bundle_sha256"], "technical_checks": "pass",
                    "policy_review": "pending", "production_approved": False}
        return self._stage("03-validate", work)

    def publish(self, channel="demo", review_path: Path | None = None) -> dict:
        """Publish a technical demo or a release backed by explicit policy review."""
        checked = self._require("03-validate")

        def work(stage):
            bundle = load(self.run / "02-curate/bundle.json")
            if checked["bundle_sha256"] != sha(encode(bundle)):
                raise ValueError("Validated bundle was modified")
            if bundle["input_hashes"] != bundle_inputs(self.root, bundle):
                raise ValueError("Inputs changed before publication")
            if channel not in {"demo", "production"}:
                raise ValueError("Unknown release channel")
            review, validity = None, {}
            customer = bundle.get("format") == CORPUS_FORMAT
            if channel == "production":
                if review_path is None:
                    raise ValueError("Production requires an explicit policy review file")
                if customer:
                    raise ValueError("The customer corpus is available for demo only pending policy review")
                review = load(review_path)
                active, validity = policy_gate(bundle, review)
            elif customer:
                active = list(bundle["records"])
            else:
                # Demo publication attests technical integrity, not policy validity.
                active = [
                    note_id for note_id, note in bundle["notes"].items()
                    if note["status"] not in {"superseded", "retired"}
                    and not any(bundle["faqs"][e["faq_id"]]["review_flags"] for e in note["evidence"])
                ]
            release_id = channel + "-" + sha(encode({
                "bundle": checked["bundle_sha256"], "review": review, "channel": channel,
            }))[:16]
            releases = self.root / "runtime/releases"
            releases.mkdir(parents=True, exist_ok=True)
            destination = releases / release_id
            if not destination.exists():
                temporary = Path(tempfile.mkdtemp(prefix=".publish-", dir=releases))
                try:
                    write(temporary / "bundle.json", bundle)
                    if customer:
                        # Structured station fields use exact lookup and cannot crowd the policy index.
                        BM25Index.build_documents(temporary / "index.sqlite", (
                            (key, record.get("article", record["title"]), record["text"])
                            for key, record in bundle["records"].items()
                            if record["record_type"] != "station"
                        ))
                    else:
                        BM25Index.build(temporary / "index.sqlite", bundle, active)
                    for source in bundle["sources"]:
                        relative = source.get("release_file") or f"sources/{source['source_id']}.html"
                        target = temporary / relative
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(self.root / source["snapshot"], target)
                        if sha(target.read_bytes()) != source["sha256"]:
                            raise ValueError(f"Source changed while publishing: {source['source_id']}")
                    if review is not None:
                        write(temporary / "policy-review.json", review)
                    hashes = {
                        str(path.relative_to(temporary)): sha(path.read_bytes())
                        for path in sorted(temporary.rglob("*")) if path.is_file()
                    }
                    manifest = {
                        "release_id": release_id, "channel": channel, "workflow_run_id": self.run_id,
                        "as_of": bundle["as_of"], "created_at": now(),
                        "policy_status": "reviewed" if review else "pending_demo_only",
                        **({"dataset_id": bundle["dataset_id"], "record_counts": bundle["record_counts"]}
                           if customer else {"active_note_ids": sorted(active), "validity": validity}),
                        "file_sha256": hashes,
                    }
                    write(temporary / "manifest.json", manifest)
                    (temporary / "check.md").write_text("pass\n\nImmutable package built and indexed.\n", encoding="utf-8")
                    try:
                        temporary.rename(destination)
                    except OSError:
                        if not destination.is_dir():
                            raise
                        # Another run may already have published this content-addressed release.
                finally:
                    if temporary.exists():
                        shutil.rmtree(temporary)
            # Verify all files before switching the channel's current pointer.
            load_release(self.root, channel, release_id)
            pointer = releases / ("current-" + channel + ".json")
            activate = customer or channel == "production" or not pointer.exists()
            if activate:
                # Independent publications use separate temporary pointer files.
                with tempfile.NamedTemporaryFile(dir=releases, prefix=".pointer-", delete=False) as staging:
                    staging_pointer = Path(staging.name)
                    try:
                        staging.write(encode({"release_id": release_id}))
                        staging.flush()
                        if customer or channel == "production":
                            staging_pointer.replace(pointer)
                        else:
                            # A sample may seed an empty workspace, but cannot undo a concurrent migration.
                            try:
                                pointer.hardlink_to(staging_pointer)
                            except FileExistsError:
                                activate = False
                    finally:
                        staging_pointer.unlink(missing_ok=True)
            counts = ({"dataset_id": bundle["dataset_id"], "record_counts": bundle["record_counts"]}
                      if customer else {"active_notes": len(active)})
            return {"release_id": release_id, "channel": channel, "activated": activate, **counts,
                    "policy_status": "reviewed" if review else "pending_demo_only"}
        return self._stage("04-publish", work)


def policy_gate(bundle: dict, review: dict) -> tuple[list[str], dict]:
    """Do not invent a reviewer, policy dates, or approvals from technical checks."""
    if (review.get("decision") != "approved"
            or not isinstance(review.get("reviewer"), str) or not review["reviewer"].strip()):
        raise ValueError("Policy review must name a reviewer and an approved decision")
    if review.get("bundle_sha256") != sha(encode(bundle)):
        raise ValueError("Policy review targets a different bundle version")
    reviewed_at = date.fromisoformat(review["reviewed_at"]).isoformat()
    if reviewed_at > bundle["as_of"]:
        raise ValueError("Review date is later than this release snapshot date")
    approved = review.get("approved_notes", {})
    if not approved:
        raise ValueError("Policy review approves no knowledge")
    validity = {}
    for note_id, approval in approved.items():
        note = bundle["notes"][note_id]
        if approval["file_sha256"] != note["file_sha256"]:
            raise ValueError(f"Review targets a different note version: {note_id}")
        start = date.fromisoformat(approval["effective_from"]).isoformat()
        end = date.fromisoformat(approval["effective_to"]).isoformat()
        if not start <= bundle["as_of"] <= end:
            raise ValueError(f"Review validity does not cover the release date: {note_id}")
        if note["status"] in {"retired", "superseded"}:
            raise ValueError(f"Cannot publish retired knowledge: {note_id}")
        flags = {
            flag for evidence in note["evidence"]
            for flag in bundle["faqs"][evidence["faq_id"]]["review_flags"]
        }
        if flags - set(approval.get("resolved_flags", [])):
            raise ValueError(f"Unresolved policy flags: {note_id}")
        validity[note_id] = {
            "effective_from": start, "effective_to": end,
            "resolved_flags": sorted(approval.get("resolved_flags", [])),
        }
    bindings = {
        fact["key"] for note_id in approved
        for fact in bundle["notes"][note_id].get("facts", [])
    }
    for contract in bundle["contracts"]:
        if not set(contract["required_fact_keys"]).issubset(bindings):
            raise ValueError(f"Review does not cover task facts: {contract['id']}")
    return sorted(approved), validity


def release_directory(root: Path, channel, release_id):
    """Select one immutable release; always reread an unpinned channel pointer."""
    if channel not in {"demo", "production"}:
        raise ValueError("Unknown release channel")
    releases = root / "runtime/releases"
    if release_id is None:
        pointer = releases / ("current-" + channel + ".json")
        if not pointer.exists():
            raise ValueError(f"No {channel} release; publish a release first")
        release_id = load(pointer)["release_id"]
    return releases / identifier(release_id)


def load_release(root: Path, channel="production", release_id: str | None = None):
    """Read immutable content, never mutable working notes at query time."""
    directory = release_directory(root, channel, release_id)
    manifest = load(directory / "manifest.json")
    if manifest["release_id"] != directory.name or manifest["channel"] != channel:
        raise ValueError("Release identity or channel mismatch")
    base, hashes = directory.resolve(), manifest["file_sha256"]
    for name, expected in hashes.items():
        path = (directory / name).resolve()
        if not path.is_relative_to(base) or sha(path.read_bytes()) != expected:
            raise ValueError(f"Release integrity check failed: {name}")
    bundle = load(directory / "bundle.json")
    if bundle.get("format") == CORPUS_FORMAT:
        validate_customer_bundle(bundle)
    else:
        validate_bundle(bundle)
    for source in bundle["sources"]:
        relative = source.get("release_file") or f"sources/{source['source_id']}.html"
        # 文件刚通过清单哈希检查时，只需再核对原文登记的哈希；旧包缺少清单项则逐份读取。
        if relative in hashes and hashes[relative] == source["sha256"]:
            continue
        path = (directory / relative).resolve()
        if not path.is_relative_to(base) or sha(path.read_bytes()) != source["sha256"]:
            raise ValueError(f"Release source lineage mismatch: {source['source_id']}")
    return bundle, manifest, directory


def save_trace(root: Path, result: dict) -> Path:
    """Persist query evidence and route actionable failures back to maintenance."""
    run_id = "query-" + uuid.uuid4().hex[:12]
    path = root / "runtime/queries" / run_id / "trace.json"
    write(path, {**result, "trace_id": run_id, "created_at": now()})
    if (result["action"] in {"refuse_unsupported", "request_policy_review", "requires_tool"}
        or (result["action"] == "evidence_only" and result["missing_facts"])):
        queue_path = root / "runtime/operations/queue.json"
        queue = load(queue_path) if queue_path.exists() else {}
        key = sha(encode([result["question"], result.get("contract_id"), result["stop_reason"]]))[:16]
        existing = queue.get(key, {})
        queue[key] = {
            "id": key, "status": existing.get("status", "open"),
            "kind": "policy_review" if result["action"] == "request_policy_review" else
                    "tool_capability" if result["action"] == "requires_tool" else "evidence_gap",
            "reason": result["stop_reason"], "question": result["question"],
            "trace_id": run_id, "release_id": result["release_id"],
            "occurrences": existing.get("occurrences", 0) + 1,
        }
        write(queue_path, queue)
    return path
