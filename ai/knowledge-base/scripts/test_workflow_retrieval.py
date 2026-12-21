"""Regression tests for publication gates and genuine multi-hop evidence recovery."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from kb_core import ROOT, compile_bundle, encode, load, sha, write
from kb_retrieval import BM25Index, Retriever
from kb_workflow import Pipeline, load_release, policy_gate, save_trace

QUESTION = "孩子已符合免费携带条件，但想单独坐一个座位，买票要准备什么？"


class WorkflowTest(unittest.TestCase):
    """Use isolated workspaces; never create a real production approval."""

    def setUp(self):
        """Copy only working inputs, excluding reference checkouts and runtime."""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        for name in ["data", "knowledge", "retrieval"]:
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns("external", "__pycache__"))

    def tearDown(self):
        """All fake review records remain in the test's temporary workspace."""
        self.temporary.cleanup()

    def prepare(self):
        """Advance through all technical gates."""
        pipeline = Pipeline(self.root)
        pipeline.ingest(sample=True)
        pipeline.curate()
        pipeline.validate()
        return pipeline

    def published(self):
        """Create an explicit demo release and a read session."""
        pipeline = self.prepare()
        pipeline.publish()
        bundle, manifest, directory = load_release(self.root, "demo")
        return pipeline, Retriever(bundle, manifest, directory / "index.sqlite")

    def review_fixture(self, bundle):
        """This fake reviewer exists only to exercise the production code path."""
        return {
            "reviewer": "UNIT-TEST-ONLY", "reviewed_at": "2026-12-11", "decision": "approved",
            "bundle_sha256": sha(encode(bundle)),
            "approved_notes": {
                note_id: {
                    "file_sha256": note["file_sha256"], "effective_from": "2026-12-11",
                    "effective_to": "2027-01-10", "resolved_flags": [],
                }
                for note_id, note in bundle["notes"].items() if note["kind"] == "concept"
            },
        }

    def test_pipeline_produces_checks_and_generated_knowledge(self):
        """Source cards are generated products, with real evidence lineage."""
        pipeline = self.prepare()
        publication = pipeline.publish()
        self.assertEqual(publication["channel"], "demo")
        for stage in ["01-ingest", "02-curate", "03-validate", "04-publish"]:
            self.assertEqual((pipeline.run / stage / "check.md").read_text().splitlines()[0], "pass")
        self.assertEqual(len(list((pipeline.run / "02-curate/notes").glob("*.md"))), 33)
        bundle, manifest, _ = load_release(self.root, "demo")
        self.assertEqual(manifest["policy_status"], "pending_demo_only")
        self.assertEqual(len(bundle["faqs"]), 26)
        self.assertTrue(all("key_points" not in note for note in bundle["notes"].values()))
        with self.assertRaisesRegex(ValueError, "No production release"):
            load_release(self.root)

    def test_cannot_skip_stages_or_publish_production_without_review(self):
        """A technical pass cannot silently turn into policy approval."""
        pipeline = Pipeline(self.root)
        with self.assertRaisesRegex(ValueError, "Stage must pass"):
            pipeline.curate()
        pipeline = self.prepare()
        with self.assertRaisesRegex(ValueError, "explicit policy review"):
            pipeline.publish("production")
        self.assertTrue((pipeline.run / "04-publish/check.md").read_text().startswith("fail:"))
        self.assertFalse((self.root / "runtime/releases/current-production.json").exists())

    def test_unsupported_quote_stops_curation_and_persists_failure(self):
        """Bad source support cannot advance to a release."""
        path = self.root / "knowledge/K-CHILD-IDENTITY.md"
        path.write_text(path.read_text().replace("请使用儿童本人有效身份证件购票。", "invented quote"), encoding="utf-8")
        pipeline = Pipeline(self.root)
        pipeline.ingest(sample=True)
        with self.assertRaisesRegex(ValueError, "Quote not found"):
            pipeline.curate()
        self.assertTrue((pipeline.run / "02-curate/check.md").read_text().startswith("fail:"))
        with self.assertRaisesRegex(ValueError, "Stage must pass"):
            pipeline.validate()

    def test_changed_inputs_and_modified_package_block_publication(self):
        """Checks bind content versions, not merely the existence of check.md."""
        pipeline = self.prepare()
        path = pipeline.run / "02-curate/bundle.json"
        value = load(path)
        value["as_of"] = "2026-12-12"
        write(path, value)
        with self.assertRaisesRegex(ValueError, "Validated bundle was modified"):
            pipeline.publish()
        another = self.prepare()
        note = self.root / "knowledge/K-CHILD-AGE.md"
        note.write_text(note.read_text() + "\nchanged\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Inputs changed"):
            another.publish()

    def test_release_is_immutable_and_tampered_index_is_detected(self):
        """Working notes can evolve without mutating a previously frozen release."""
        pipeline, retriever = self.published()
        try:
            original = retriever.ask(QUESTION, candidate_k=1)
        finally:
            retriever.close()
        note = self.root / "knowledge/K-CHILD-IDENTITY.md"
        note.write_text("working draft changed", encoding="utf-8")
        bundle, manifest, directory = load_release(self.root, "demo")
        reader = Retriever(bundle, manifest, directory / "index.sqlite")
        try:
            self.assertEqual(reader.ask(QUESTION, candidate_k=1)["answer"], original["answer"])
        finally:
            reader.close()
        with (directory / "index.sqlite").open("ab") as stream:
            stream.write(b"tamper")
        with self.assertRaisesRegex(ValueError, "integrity check failed"):
            load_release(self.root, "demo")

    def test_multi_hop_fills_gap_and_retains_previous_fact(self):
        """Use identical root-query budgets to demonstrate a causal improvement."""
        _, retriever = self.published()
        try:
            baseline = retriever.ask(QUESTION, candidate_k=1, max_hops=0)
            result = retriever.ask(QUESTION, candidate_k=1, max_hops=2)
        finally:
            retriever.close()
        self.assertIn("child.ticket.identity_owner", baseline["missing_facts"])
        self.assertEqual(result["action"], "answer_from_evidence")
        self.assertEqual(len(result["trace"]), 2)
        self.assertEqual(result["trace"][1]["new_facts"], ["child.ticket.identity_owner"])
        self.assertEqual(len(result["facts"]), 2)
        self.assertTrue(all(row["original_question"] == QUESTION for row in result["trace"]))
        self.assertEqual({cite["note_id"] for cite in result["citations"]},
                         {"K-CHILD-FREE-SEAT", "K-CHILD-IDENTITY"})

    def test_missing_false_and_conflicting_context_never_becomes_true(self):
        """Do not fill personal details using retrieved policy text."""
        _, retriever = self.published()
        try:
            missing = retriever.ask("孩子想单独坐一个座位，怎么买票？")
            false = retriever.ask("孩子不符合免费携带条件，想单独坐一个座位。")
            conflict = retriever.ask(QUESTION, context={"separate_seat": False})
            with self.assertRaisesRegex(ValueError, "must be boolean"):
                retriever.ask(QUESTION, context={"separate_seat": "false"})
        finally:
            retriever.close()
        self.assertEqual(missing["action"], "ask_clarification")
        self.assertIn("eligible_for_free_travel", missing["missing_context"])
        self.assertEqual(false["stop_reason"], "outside_task_applicability")
        self.assertEqual(conflict["action"], "ask_clarification")
        self.assertEqual(conflict["context_conflicts"], ["separate_seat"])

    def test_after_departure_change_uses_terminal_rule(self):
        """A negative rule must stop before producing an inapplicable channel answer."""
        _, retriever = self.published()
        try:
            result = retriever.ask(
                "网站买的票开车后改签了，现在还没开车也没检票，取消行程怎么退？",
                candidate_k=20,
            )
        finally:
            retriever.close()
        self.assertEqual(result["action"], "answer_from_evidence")
        self.assertEqual(result["stop_reason"], "terminal_rule")
        self.assertEqual(result["answer"], "开车后改签的车票不能退票。")

    def test_tool_policy_and_date_routes_and_feedback_queue(self):
        """Unanswered questions become inspectable maintenance items."""
        _, retriever = self.published()
        try:
            live = retriever.ask("明天G101还有余票吗？")
            policy = retriever.ask("现在怎么领取纸质报销凭证？")
            date_result = retriever.ask(QUESTION, as_of="2026-12-12")
            generic = retriever.ask("儿童可以单独乘车吗？")
        finally:
            retriever.close()
        self.assertEqual(live["action"], "requires_tool")
        self.assertEqual(policy["action"], "request_policy_review")
        self.assertEqual(date_result["stop_reason"], "snapshot_date_only")
        self.assertEqual(generic["action"], "evidence_only")
        save_trace(self.root, live)
        save_trace(self.root, live)
        queue = load(self.root / "runtime/operations/queue.json")
        self.assertEqual(len(queue), 1)
        self.assertEqual(next(iter(queue.values()))["occurrences"], 2)

    def test_production_review_binds_note_versions_and_dates(self):
        """A successful production-path test does not approve this workspace."""
        pipeline = self.prepare()
        bundle = load(pipeline.run / "02-curate/bundle.json")
        review = self.review_fixture(bundle)
        stale = copy.deepcopy(review)
        stale["approved_notes"]["K-CHILD-IDENTITY"]["file_sha256"] = "stale"
        with self.assertRaisesRegex(ValueError, "different note version"):
            policy_gate(bundle, stale)
        path = self.root / "review.json"
        write(path, review)
        pipeline.publish("production", path)
        content, manifest, directory = load_release(self.root, "production")
        reader = Retriever(content, manifest, directory / "index.sqlite")
        try:
            self.assertEqual(reader.ask(QUESTION)["action"], "answer_from_evidence")
            self.assertEqual(reader.ask(QUESTION, as_of="2027-02-01")["action"], "request_policy_review")
        finally:
            reader.close()
        self.assertNotEqual(self.root.resolve(), ROOT.resolve())

    def test_policy_review_cannot_be_reused_for_changed_sources_or_contracts(self):
        """Note hashes alone cannot approve a different source or task package."""
        bundle = compile_bundle(self.root)
        review = self.review_fixture(bundle)
        changed = copy.deepcopy(bundle)
        changed["contracts"][0]["goal"] = "changed task"
        with self.assertRaisesRegex(ValueError, "different bundle version"):
            policy_gate(changed, review)

    def test_review_flags_are_excluded_from_demo_index(self):
        """A high BM25 score must not revive an unresolved old workflow."""
        pipeline = self.prepare()
        pipeline.publish()
        bundle, manifest, directory = load_release(self.root, "demo")
        self.assertNotIn("FAQ-REFUND-07", manifest["active_note_ids"])
        reader = Retriever(bundle, manifest, directory / "index.sqlite")
        try:
            hits = reader.index.search("退票费报销凭证", set(manifest["active_note_ids"]), 100)
        finally:
            reader.close()
        self.assertNotIn("FAQ-REFUND-07", {item["id"] for item in hits})


class LexicalBridgeTest(unittest.TestCase):
    """Exercise a true lexical bridge, including the root evidence in citations."""

    def product_bundle(self):
        """The warranty source deliberately contains no occurrence of Nora."""
        faqs = {
            "P": {"answer": "Nora follows R17.", "review_flags": [],
                  "source_url": "fixture:product", "source_locator": "paragraph 1"},
            "W": {"answer": "R17 warranty is two years.", "review_flags": [],
                  "source_url": "fixture:warranty", "source_locator": "paragraph 2"},
        }
        notes = {}
        for note_id, faq_id, title, keys, facts, terms in [
            ("PRODUCT", "P", "Nora", ["product.policy"], [], ["R17"]),
            ("WARRANTY", "W", "R17", ["warranty.duration"],
             [{"key": "warranty.duration", "text": "two years", "when": {},
               "faq_id": "W", "quote": "R17 warranty is two years."}], []),
        ]:
            notes[note_id] = {
                "id": note_id, "kind": "concept", "scope": "ordinary_domestic_rail",
                "title": title, "summary": faqs[faq_id]["answer"], "body": faqs[faq_id]["answer"],
                "provides": keys, "facts": facts, "expansion_terms": terms, "relations": [],
                "evidence": [{"faq_id": faq_id, "quote": faqs[faq_id]["answer"]}],
                "boundaries": "fixture only", "open_claims": "", "effective_from": None,
                "effective_to": None,
            }
        return {
            "as_of": "2026-12-11", "notes": notes, "faqs": faqs,
            "contracts": [{
                "id": "warranty", "scope": "ordinary_domestic_rail",
                "match_all": [["Nora"]], "context_slots": [],
                "required_fact_keys": ["warranty.duration"],
            }],
        }

    def test_term_expansion_discovers_disconnected_source(self):
        """No curated relation or gold-answer lookup can connect these sources."""
        bundle = self.product_bundle()
        manifest = {"release_id": "fixture", "channel": "demo",
                    "policy_status": "fixture", "active_note_ids": list(bundle["notes"])}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.sqlite"
            BM25Index.build(path, bundle, manifest["active_note_ids"])
            reader = Retriever(bundle, manifest, path)
            try:
                one = reader.ask("Nora", max_hops=0, candidate_k=1)
                result = reader.ask("Nora", max_hops=2, candidate_k=1)
            finally:
                reader.close()
        self.assertNotEqual(one["action"], "answer_from_evidence")
        self.assertNotIn("Nora", bundle["faqs"]["W"]["answer"])
        self.assertEqual(result["answer"], "two years")
        self.assertEqual(result["trace"][1]["decisions"][0]["via"], "term")
        self.assertEqual([cite["note_id"] for cite in result["citations"]], ["PRODUCT", "WARRANTY"])

    def test_conflicting_fact_values_require_review(self):
        """Different evidence values do not get silently overwritten by scores."""
        bundle = self.product_bundle()
        conflicting = copy.deepcopy(bundle["notes"]["WARRANTY"])
        conflicting.update({"id": "OTHER", "title": "Nora R17", "summary": "Nora R17"})
        conflicting["facts"][0]["text"] = "three years"
        bundle["notes"]["OTHER"] = conflicting
        bundle["notes"]["WARRANTY"]["title"] = "Nora R17"
        manifest = {"release_id": "fixture", "channel": "demo",
                    "policy_status": "fixture", "active_note_ids": list(bundle["notes"])}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.sqlite"
            BM25Index.build(path, bundle, manifest["active_note_ids"])
            reader = Retriever(bundle, manifest, path)
            try:
                result = reader.ask("Nora", candidate_k=20)
            finally:
                reader.close()
        self.assertEqual(result["action"], "request_policy_review")
        self.assertEqual(result["stop_reason"], "conflicting_facts")


if __name__ == "__main__":
    unittest.main()
