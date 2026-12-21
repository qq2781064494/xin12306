"""Validate source parsing, boundary rules and separation of historical references."""

import json
import unittest
from pathlib import Path

from railway_large_qa import child_ticket_counts, luggage_limits
from railway_large_sources import (
    CUSTOMER_OUTPUT, archive_text, article_chunks, parse_stations, parse_trains, rendered_js_text,
)


class LargeSourceTest(unittest.TestCase):
    """Use small fixtures for correctness, not massive repeated integration runs."""

    def test_train_rows_are_dated_observations_not_independent_routes(self):
        """Two dates may describe one train/endpoint record."""
        content = "var train_list=" + json.dumps({
            day: {"G": [{"station_train_code": "G1(甲站-乙站)", "train_no": "INTERNAL-1"}]}
            for day in ["2022-08-17", "2022-08-18"]
        }, ensure_ascii=False)
        routes, services, summary = parse_trains(content)
        self.assertEqual(len(routes), 1)
        self.assertEqual(len(services), 2)
        self.assertEqual(summary["service_dates"], 2)
        self.assertEqual(routes[0]["temporal_status"], "historical_snapshot")

    def test_station_javascript_expressions_are_not_executed(self):
        """Only an actual literal station string is accepted."""
        with self.assertRaises((ValueError, SyntaxError)):
            parse_stations("var station_names = (() => 'untrusted expression')();")

    def test_archive_body_and_article_offsets(self):
        """Do not split on inline references or index surrounding navigation."""
        text = archive_text(
            '<nav>菜单</nav><div class=TRS_Editor><style>ignored</style>'
            '<p>第一条 根据第二条 处理。</p><p>第二条 具体条款。</p></div><footer>页尾</footer>'
        )
        self.assertNotIn("菜单", text)
        self.assertNotIn("ignored", text)
        self.assertNotIn("页尾", text)
        passages = article_chunks(text, "测试规程")
        self.assertEqual(len(passages), 2)
        for passage in passages:
            self.assertEqual(text[passage["char_start"]:passage["char_end"]], passage["text"])

    def test_rendered_text_extraction_does_not_evaluate_scripts(self):
        """Non-rendered strings and arbitrary expressions do not become source text."""
        content = (
            'const ignored="not rendered"; t._v("第一条 测试。");'
            't._v("第二条 自2026年6月1日起施行。");'
        )
        text = rendered_js_text(content)
        self.assertIn("第一条", text)
        self.assertNotIn("not rendered", text)


class SimulationBoundaryTest(unittest.TestCase):
    """Expected values are independently specified boundary cases."""

    def test_child_ticket_boundaries_and_free_child_quotas(self):
        """Six and fourteen are distinct boundaries, with adult and seat conditions."""
        examples = [
            ((5, 1, 2, False), {"free": 1, "child_discount": 1, "full_price": 0}),
            ((5, 2, 2, False), {"free": 2, "child_discount": 0, "full_price": 0}),
            ((5, 1, 1, True), {"free": 0, "child_discount": 1, "full_price": 0}),
            ((6, 1, 1, False), {"free": 0, "child_discount": 1, "full_price": 0}),
            ((13, 1, 3, False), {"free": 0, "child_discount": 3, "full_price": 0}),
            ((14, 1, 2, False), {"free": 0, "child_discount": 0, "full_price": 2}),
        ]
        for arguments, expected in examples:
            with self.subTest(arguments=arguments):
                self.assertEqual(child_ticket_counts(*arguments), expected)
        with self.assertRaises(ValueError):
            child_ticket_counts(5, 0, 1, False)

    def test_luggage_aggregate_piece_and_size_limits_are_separate(self):
        """A diplomatic total allowance does not remove the single-piece limit."""
        self.assertTrue(luggage_limits("其他旅客", False, 20, 20, 160)["meets_free_standard"])
        self.assertFalse(luggage_limits("其他旅客", False, 21, 20, 160)["meets_free_standard"])
        self.assertTrue(luggage_limits("外交人员", False, 35, 20, 160)["meets_free_standard"])
        self.assertFalse(luggage_limits("外交人员", False, 35, 21, 160)["piece_within_limit"])
        self.assertTrue(luggage_limits("儿童", True, 10, 10, 130)["meets_free_standard"])
        self.assertFalse(luggage_limits("儿童", True, 10, 10, 131)["size_within_limit"])


@unittest.skipUnless((CUSTOMER_OUTPUT / "manifest.json").exists(), "customer dataset not built")
class LargeExportTest(unittest.TestCase):
    """Check the delivered primary dataset independently of optional history."""

    def test_customer_manifest_has_no_historical_train_dependency(self):
        """A large customer dataset must remain large without date repetitions."""
        directory = CUSTOMER_OUTPUT
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(manifest["derived_qa_count"], 100000)
        self.assertEqual(manifest["historical_train_rows"], 0)
        self.assertEqual(manifest["profile"], "customer_service_only")
        sources = json.loads((directory / "sources.json").read_text(encoding="utf-8"))
        self.assertNotIn("trains", {source["id"] for source in sources})
        acquisition = json.loads((directory / "acquisition.json").read_text(encoding="utf-8"))
        self.assertEqual({source["id"] for source in acquisition["sources"]},
                         {"stations", "current-rules-page", "current-rules"})
        with (directory / "corpus.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                self.assertNotEqual(row["record_type"], "historical_train_record")
                self.assertNotEqual(row["temporal_status"], "archival_policy_requires_review")


if __name__ == "__main__":
    unittest.main()
