"""Exercise document intake, draft validation and SAG2 through the public search entry."""

import json
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from check_knowledge import read_note
from kb_core import ROOT, encode
from kb_document_icm import check_draft, prepare
from kb_document_search import materialize, publish_demo, snapshot
from kb_documents import library

sys.path.insert(0, str(ROOT))
from kb import search  # noqa: E402


class DocumentSearchTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        context = library(self.root, "manuals", create=True)
        self.store = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.store.categories("Products")
        self.store.categories("Policies")

    def draft(self, content, *, document=None, category="Products"):
        version = self.store.upload("guide.md", BytesIO(content.encode()), document)
        self.store.classify(version["id"], category)
        return version, prepare(self.store, version["id"])

    def ask(self, question, **options):
        return search(question, root=self.root, space="manuals", channel="demo", **options)

    def publish(self, draft):
        check_draft(self.store, draft["run_id"])
        return publish_demo(self.store, draft["run_id"])["release_id"]

    def edit_note(self, draft, change):
        # Simulate a curator writing to the draft only. Source files stay independently verifiable.
        path = Path(draft["draft"]) / "concepts/b1.md"
        meta, body = read_note(path)
        change(meta)
        path.write_text("---\n" + encode(meta).decode() + "---\n" + body, encoding="utf-8")

    def test_unlinked_documents_and_category_filter(self):
        _, first = self.draft("# Vega\nVega follows Q-910.")
        self.assertFalse(self.ask("Vega")["citations"])
        old_release = self.publish(first)
        _, second = self.draft("# Q-910\nQ-910 coverage lasts five months.", category="Policies")
        self.publish(second)
        result = self.ask("Vega")
        self.assertEqual(len(result["citations"]), 2)
        source, rule = result["citations"]
        self.assertEqual(rule["parent"], source["evidence_id"])
        self.assertEqual(rule["bridge_term"], "Q-910")
        self.assertIn("five months", rule["sources"][0]["quote"])
        self.assertEqual(rule["sources"][0]["locator"]["line_start"], 2)
        self.assertEqual(len(self.ask("Vega", category="Products")["citations"]), 1)
        self.assertEqual(len(self.ask("Vega", release_id=old_release)["citations"]), 1)
        self.assertFalse(self.ask("Vega", category="Policies")["citations"])
        with self.assertRaises(ValueError):
            search("Vega", root=self.root, space="manuals", channel="production")

    def test_notes_route_to_originals_and_open_claims_stay_out(self):
        _, draft = self.draft("# Switch\nPress the blue button.\n## Warning\nDisconnect power.")
        self.edit_note(draft, lambda meta: meta.update(aliases=["Restart"], related=["b2"]))
        path = Path(draft["draft"]) / "concepts/b1.md"
        path.write_text(path.read_text(encoding="utf-8") + "\nPrivateHypothesis", encoding="utf-8")
        self.publish(draft)
        result = self.ask("Restart")
        self.assertEqual([row["via"] for row in result["citations"]], ["bm25", "concept_ref"])
        self.assertEqual(result["citations"][0]["sources"][0]["quote"].strip(), "Press the blue button.")
        self.assertNotIn("PrivateHypothesis", json.dumps(result))
        self.assertFalse(self.ask("PrivateHypothesis")["citations"])

    def test_cross_document_candidates_require_acceptance_and_keep_category_scope(self):
        source, policy = self.draft("# Battery maintenance\nBattery maintenance requires power off.", category="Policies")
        self.publish(policy)
        _, draft = self.draft("# Battery service\nBattery maintenance instructions.")
        path = Path(draft["draft"]) / "concepts/b1.md"
        meta, _ = read_note(path)
        external = [c for c in meta["relation_candidates"] if c.get("version_id")]
        self.assertTrue(external)
        self.assertEqual(external[0]["version_id"], source["id"])
        checked = check_draft(self.store, draft["run_id"])
        self.assertEqual(checked["check"], "pass")
        self.edit_note(draft, lambda m: m.update(aliases=["Reboot"], external_related=[external[0]]))
        self.publish(draft)
        _, docs = snapshot(self.store)
        records = materialize(docs)
        self.assertTrue(any(ref["target"] == source["id"] + "-b1"
                            for row in records.values() for ref in row["references"]))
        self.assertEqual(len(self.ask("Reboot", category="Products")["citations"]), 1)
        self.assertEqual(len(self.ask("Reboot")["citations"]), 2)

        _, invalid = self.draft("# Other\nDifferent content.")
        self.edit_note(invalid, lambda m: m.update(external_related=[{"version_id": source["id"], "block": "absent"}]))
        with self.assertRaisesRegex(ValueError, "跨文档关联"):
            check_draft(self.store, invalid["run_id"])

    def test_recategorizing_one_version_preserves_its_notes_and_old_release(self):
        """A new classification applies to search only after the next publication."""
        version, draft = self.draft("# Switch\nPress the button.")
        self.edit_note(draft, lambda meta: meta.update(aliases=["Restart"]))
        old = self.publish(draft)
        self.store.classify(version["id"], "Policies")
        self.assertTrue(self.ask("Restart", category="Products")["citations"])
        updated = prepare(self.store, version["id"])
        self.publish(updated)
        self.assertFalse(self.ask("Restart", category="Products")["citations"])
        self.assertTrue(self.ask("Restart", category="Policies")["citations"])
        self.assertTrue(self.ask("Restart", release_id=old, category="Products")["citations"])

    def test_several_concepts_share_one_original_and_quote_location(self):
        """An additional concept is searchable without duplicating the original in the index."""
        _, draft = self.draft("# Route\nNorth is open. South is closed.")
        path = Path(draft["draft"]) / "concepts/south.md"
        meta = {"id": "south", "title": "Closure", "aliases": [], "related": [],
                "evidence": [{"block": "b1", "quote": "South is closed."}]}
        path.write_text("---\n" + encode(meta).decode() + "---\n# Closure\n", encoding="utf-8")
        self.publish(draft)
        answer = self.ask("Closure")
        self.assertEqual(len(answer["citations"]), 1)
        self.assertEqual(len(answer["citations"][0]["concepts"]), 2)
        self.assertIn("North is open.", answer["citations"][0]["sources"][0]["quote"])

    def test_tampered_or_stale_draft_cannot_replace_a_searchable_version(self):
        original, first = self.draft("# Vega\nOld guidance.")
        old = self.publish(first)
        second, draft = self.draft("# Vega\nNew guidance.", document=original["document_id"])
        check_draft(self.store, draft["run_id"])
        self.edit_note(draft, lambda meta: meta.update(aliases=["fresh"]))
        with self.assertRaisesRegex(ValueError, "Check this exact"):
            publish_demo(self.store, draft["run_id"])
        self.edit_note(draft, lambda meta: meta["evidence"][0].update(quote="fabricated"))
        with self.assertRaisesRegex(ValueError, "Quote"):
            check_draft(self.store, draft["run_id"])
        self.assertEqual(self.ask("Vega")["release_id"], old)
        refreshed = prepare(self.store, second["id"])
        with self.assertRaisesRegex(ValueError, "Outdated"):
            check_draft(self.store, draft["run_id"])
        check_draft(self.store, refreshed["run_id"])
        with patch("kb_document_search.BM25Index.build_documents", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                publish_demo(self.store, refreshed["run_id"])
        self.assertEqual(self.ask("Vega")["release_id"], old)
        self.publish(refreshed)
        self.assertEqual(self.ask("Vega")["citations"][0]["version"], 2)
        self.assertEqual(self.ask("Vega", release_id=old)["citations"][0]["version"], 1)

    def test_broken_links_wrong_source_and_stale_classification_block_publication(self):
        version, draft = self.draft("# Routing\nRoute note.")
        self.edit_note(draft, lambda meta: meta.update(related=["absent"]))
        with self.assertRaisesRegex(ValueError, "Broken concept"):
            check_draft(self.store, draft["run_id"])
        self.store.classify(version["id"], "Policies")
        with self.assertRaisesRegex(ValueError, "Outdated"):
            check_draft(self.store, draft["run_id"])
        new_draft = prepare(self.store, version["id"])
        Path(version["raw_path"]).write_bytes(b"Changed")
        with self.assertRaisesRegex(ValueError, "Original file changed"):
            check_draft(self.store, new_draft["run_id"])
