"""Focused regression tests for provenance and HTML extraction."""

import json
import tempfile
import unittest
from pathlib import Path

from prepare_data import FAQParser, ROOT, assemble, digest, scenario_split


class PreparationTest(unittest.TestCase):
    """Test boundaries that can silently corrupt a knowledge dataset."""

    def test_navigation_scripts_and_comments_are_not_evidence(self):
        """Only visible numbered answers in q-list belong to the corpus."""
        parser = FAQParser()
        parser.feed(
            '<ul><dt>1. Navigation</dt><dd>wrong</dd></ul>'
            '<ul class="q-list"><li><dt>1. Question?</dt>'
            '<dd>Not&nbsp;allowed.<br/>Except condition A.'
            '<script>invented answer</script><!-- obsolete clause -->'
            '</dd></li></ul>'
        )
        self.assertEqual(len(parser.records), 1)
        self.assertEqual(parser.records[0][2], "Not allowed.\nExcept condition A.")

    def test_javascript_shell_is_not_accepted_as_a_faq(self):
        """A successful HTML download need not contain usable page content."""
        parser = FAQParser()
        parser.feed('<div id="app"></div><script src="page.js"></script>')
        self.assertEqual(parser.records, [])

    def test_modified_raw_source_fails_before_generation(self):
        """A stale source manifest must not silently bless changed rules."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data").mkdir()
            (root / "source.html").write_text("changed", encoding="utf-8")
            (root / "data/sources.json").write_text(json.dumps({
                "sources": [{
                    "source_id": "TEST",
                    "snapshot": "source.html",
                    "sha256": digest(b"original"),
                }]
            }), encoding="utf-8")
            for name in ["annotations", "benchmark-cases"]:
                (root / f"data/{name}.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                assemble(root)

    def test_source_and_evaluation_outputs_stay_separate(self):
        """Facts, expected answers and scenario labels have different consumers."""
        artifacts, summary = assemble(ROOT)
        self.assertEqual(summary["faq_count"], 26)
        self.assertEqual(summary["benchmark_count"], 40)
        chunks = [
            json.loads(line)
            for line in artifacts["data/processed/evidence_chunks.jsonl"].splitlines()
        ]
        self.assertTrue(all("key_points" not in item for item in chunks))
        self.assertTrue(all("expected_action" not in item for item in chunks))
        self.assertEqual(summary["published_faq_count"], 0)

    def test_scenario_split_is_stable(self):
        """A paraphrase group always receives one deterministic query split."""
        self.assertEqual(scenario_split("child-age"), scenario_split("child-age"))
        artifacts, _ = assemble(ROOT)
        groups = {
            split: {
                json.loads(line)["group"]
                for line in artifacts[f"data/evaluation/{split}.jsonl"].splitlines()
            }
            for split in ["dev", "test"]
        }
        self.assertTrue(groups["dev"].isdisjoint(groups["test"]))


if __name__ == "__main__":
    unittest.main()
