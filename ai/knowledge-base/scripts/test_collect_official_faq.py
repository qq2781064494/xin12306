"""Check that the expanded data corpus remains grounded in actual source pages."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from collect_official_faq import CatalogueParser, DatasetFAQParser, DEFAULT, build


class CollectorTest(unittest.TestCase):
    """Exercise layout differences that caused missing or misleading records."""

    def test_navigation_uses_real_labels_and_ignores_commented_links(self):
        """Cross-border pages retain a separate scope from domestic pages."""
        parser = CatalogueParser()
        parser.feed(
            '<dl><dt>购票</dt><dd id="help2_1"><a id="onlineBooking">互联网购票</a></dd></dl>'
            '<dl><dt>广深港跨境列车</dt><dd id="help11_1"><a id="gsggp">购票</a></dd></dl>'
            '<!-- <dd id="help99"><a id="fake">not a real page</a></dd> -->'
        )
        self.assertEqual(len(parser.pages), 2)
        self.assertEqual(parser.pages["gsggp"]["scope"], "cross_border_rail")
        self.assertEqual(parser.pages["onlineBooking"]["scope"], "ordinary_domestic_rail")

    def test_unnumbered_single_question_is_preserved(self):
        """Do not silently drop the illness, disruption and insured transport FAQs."""
        parser = DatasetFAQParser()
        parser.feed('<ul class="q-list"><li><dt>途中生病怎么办？</dt><dd>联系工作人员。</dd></li></ul>')
        self.assertEqual(parser.records[0][:3], (None, "途中生病怎么办？", "联系工作人员。"))

    def test_table_cells_do_not_form_invented_numbers(self):
        """Keep visible cell boundaries instead of concatenating 12 and 34."""
        parser = DatasetFAQParser()
        parser.feed(
            '<ul class="q-list"><dt>1. Limits?</dt><dd>'
            '<table><tr><td>12</td><td>34</td></tr></table></dd></ul>'
        )
        self.assertEqual(parser.records[0][2], "12\n34")

    def test_snapshot_change_invalidates_dataset(self):
        """The generated JSONL must be reproducible from exact downloaded bytes."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(DEFAULT, root / "dataset")
            target = root / "dataset/raw/children.html"
            target.write_bytes(target.read_bytes() + b"\nchanged")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                build(root / "dataset", check=True)

    def test_full_corpus_is_downloaded_not_generated(self):
        """Validate actual record counts, source scope and deduplication metadata."""
        summary = build(DEFAULT, check=True)
        rows = [
            json.loads(line) for line in (DEFAULT / "faq.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(summary["downloaded_pages"], 44)
        self.assertEqual(summary["faq_pages"], 44)
        self.assertEqual(summary["faq_count"], 263)
        self.assertEqual(summary["generated_answer_count"], 0)
        self.assertEqual(len({row["id"] for row in rows}), len(rows))
        self.assertTrue(all(row["sources"] and row["answer"] for row in rows))
        self.assertEqual(summary["scope_counts"]["cross_border_rail"], 28)


if __name__ == "__main__":
    unittest.main()
