"""Protect the full-corpus CLI path, source chains and conversational actions."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from kb_core import ROOT, load, write
from kb_corpus import DATASET
from kb_jev import JevScoringError

sys.path.insert(0, str(ROOT))
from kb import open_search, parser, run_pipeline, search  # noqa: E402

LINKED_REFUND = "前一段晚点，联程票分开退有什么区别？"
CHILD_SEAT = "小孩没到六岁，单独占个座位，买票时用谁的证件？"


class CustomerSearchTest(unittest.TestCase):
    """Build once with no generated QA or legacy notes available as search inputs."""

    @classmethod
    def setUpClass(cls):
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.root = Path(workspace.name)
        shutil.copytree(ROOT / DATASET, cls.root / DATASET, ignore=shutil.ignore_patterns("qa", "structured"))
        run = run_pipeline(cls.root, "customer-regression")
        cls.publication = run["stages"]["publish"]
        cls.reader = open_search(cls.root, "demo")
        cls.addClassCleanup(cls.reader.close)

    @staticmethod
    def articles(result):
        """Read article labels from the same citation interface the Agent receives."""
        return [row["sources"][0]["locator"].get("article") for row in result["citations"]]

    def test_default_corpus_and_source_metadata(self):
        """A standard demo query uses the full snapshot without requiring QA files."""
        self.assertEqual(self.publication["record_counts"], {
            "official_faq": 263, "policy_passage": 115, "station": 3423,
        })
        self.assertFalse((self.root / DATASET / "qa").exists())
        result = search("身份证的号码末尾有字母X，怎么输？", root=self.root, channel="demo")
        self.assertEqual(result["release_id"], self.publication["release_id"])
        self.assertEqual(result["policy_status"], "pending_demo_only")
        proof = next(cite for cite in result["citations"] if cite["evidence_id"] == "RFAQ-830f3735a09b04ab")
        self.assertIn("半角", proof["sources"][0]["quote"])
        self.assertEqual(len(proof["sources"][0]["source_sha256"]), 64)

    def test_one_call_search_shares_only_release_data_across_threads(self):
        # 改动返回值后，跨线程的另一轮仍应拿到独立引用和完整检索轨迹。
        def ask(question):
            result = search(question, root=self.root, channel="demo")
            result.pop("elapsed_ms")
            return result

        expected = ask(CHILD_SEAT)
        changed = ask(CHILD_SEAT)
        changed["citations"][0]["sources"][0]["locator"].clear()
        changed["trace"][0]["candidates"].clear()
        with patch("kb.load_release", side_effect=AssertionError("reloaded")), ThreadPoolExecutor(4) as pool:
            results = list(pool.map(ask, [CHILD_SEAT, LINKED_REFUND, CHILD_SEAT]))
            self.assertEqual(results[0], expected)
            self.assertEqual(results[2], expected)
            self.assertEqual(self.articles(results[1]), ["第五十一条", "第四十五条", "第四十六条"])

    def test_cached_release_rechecks_pointer_manifest_source_and_index(self):
        # 独立副本中修改同长度内容、切换通道指针，不触碰其他测试的已发布版本。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            releases = root / "runtime/releases"
            shutil.copytree(self.root / "runtime/releases", releases)
            release_id = self.publication["release_id"]
            folder = releases / release_id
            def query(**options):
                return search("广州南的电报码", root=root, channel="demo", **options)

            self.assertTrue(query()["citations"])
            write(releases / "current-demo.json", {"release_id": "missing"})
            with self.assertRaises(FileNotFoundError):
                query()
            self.assertEqual(query(release_id=release_id)["release_id"], release_id)
            write(releases / "current-demo.json", {"release_id": release_id})
            for path in (folder / "bundle.json", folder / "index.sqlite", next((folder / "sources").iterdir())):
                original = path.read_bytes()
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                with self.assertRaisesRegex(ValueError, "integrity"):
                    query()
                path.write_bytes(original)
                self.assertTrue(query()["citations"])
            manifest = load(folder / "manifest.json")
            write(folder / "manifest.json", {**manifest, "channel": "production"})
            with self.assertRaisesRegex(ValueError, "channel mismatch"):
                query()

    def test_open_session_binds_verified_index_before_first_question(self):
        from kb_retrieval import BM25Index

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            releases = root / "runtime/releases"
            shutil.copytree(self.root / "runtime/releases", releases)
            reader = open_search(root, "demo")
            try:
                # 验证完成后用另一个有效但空的 SQLite 文件替换同名路径，已打开的会话仍须读原索引。
                index = releases / self.publication["release_id"] / "index.sqlite"
                index.rename(index.with_suffix(".old"))
                BM25Index.build_documents(index, [])
                self.assertEqual(self.articles(reader.ask(LINKED_REFUND)), ["第五十一条", "第四十五条", "第四十六条"])
                with self.assertRaisesRegex(ValueError, "integrity"):
                    search(LINKED_REFUND, root=root, channel="demo")
            finally:
                reader.close()

    def test_link_expansion_stays_with_the_disruption_and_retains_source(self):
        """Keep the parent and linked refund clauses from one policy version."""
        one_pass = self.reader.ask(LINKED_REFUND, max_hops=0)
        expanded = self.reader.ask(LINKED_REFUND, max_hops=2)
        self.assertNotEqual(self.articles(one_pass), self.articles(expanded))
        self.assertEqual(self.articles(expanded), ["第五十一条", "第四十五条", "第四十六条"])
        self.assertTrue(all(cite["parent"] == expanded["citations"][0]["evidence_id"]
                            for cite in expanded["citations"][1:]))
        self.assertEqual(len({cite["sources"][0]["source_sha256"] for cite in expanded["citations"]}), 1)

    def test_keyword_bridge_recovers_unlinked_faq_without_changing_first_pass(self):
        """Recover the certificate FAQ from wording found in a different FAQ."""
        question = CHILD_SEAT
        target = "RFAQ-e5a1ce2625aa5106"
        parent = "RFAQ-6da3507949ebd368"
        references_only = self.reader.ask(question, expand_keywords=False)
        expanded = search(question, root=self.root, channel="demo")
        self.assertEqual(references_only["trace"][0], expanded["trace"][0])
        self.assertNotIn(target, {row["evidence_id"] for row in references_only["citations"]})
        citation = next(row for row in expanded["citations"] if row["evidence_id"] == target)
        self.assertEqual((citation["via"], citation["parent"]), ("keyword", parent))
        self.assertIn(parent, {row["evidence_id"] for row in expanded["citations"]})
        self.assertNotIn(citation["bridge_term"], question)
        self.assertIn(citation["bridge_term"], self.reader.records[parent]["text"])
        self.assertIn(citation["bridge_term"], self.reader.records[target]["title"])
        self.assertFalse(self.reader.records[parent].get("references"))
        self.assertEqual(expanded["action"], "evidence_only")

    def test_low_jev_scores_are_soft_ranks_and_not_service_failures(self):
        """An uncalibrated low score must not permanently delete a retrieved source."""
        rules = self.reader.ask(CHILD_SEAT)
        alternative = open_search(self.root, "demo", judge="jev")
        self.addCleanup(alternative.close)
        pool = rules["trace"][0]["candidates"]

        calls = []

        def decline(question, candidates, records, retained_ids, **options):
            self.assertEqual(question, CHILD_SEAT)
            if not calls:
                self.assertEqual([item["id"] for item in candidates], [item["id"] for item in pool])
                self.assertEqual(retained_ids, [])
            calls.append(candidates)
            return dict.fromkeys((item["id"] for item in candidates), 0.25), {}

        with patch.object(alternative.evidence_judge, "score", side_effect=decline) as mock:
            jev = alternative.ask(CHILD_SEAT, stop_policy="budget")
            self.assertGreaterEqual(mock.call_count, 1)
        self.assertTrue(jev["citations"])
        self.assertFalse(jev["degraded"])
        self.assertEqual(jev["effective_judge"], "jev")
        self.assertEqual(jev["coverage"], "unverified")
        self.assertTrue(all(hit["decision"] == "ranked" for row in jev["trace"] for hit in row["judgments"]))

    def test_jev_judges_each_round_with_root_question_and_prior_evidence(self):
        """Carry the root intent and supplied facts through every bounded scoring round."""
        alternative = open_search(self.root, "demo", judge="jev")
        self.addCleanup(alternative.close)
        contexts = []

        def accept(question, candidates, records, retained_ids, **options):
            self.assertEqual(question, CHILD_SEAT)
            self.assertEqual(options["context"], {"child_age": 5})
            self.assertLessEqual(len(candidates), 20)
            self.assertTrue(all(records[hit["id"]].get("scope", "ordinary_domestic_rail") == "ordinary_domestic_rail"
                                for hit in candidates))
            contexts.append(list(retained_ids))
            return dict.fromkeys((item["id"] for item in candidates), 0.8), {}

        with patch.object(alternative.evidence_judge, "score", side_effect=accept) as mock:
            result = alternative.ask(CHILD_SEAT, context={"child_age": 5}, stop_policy="budget")
        self.assertGreaterEqual(mock.call_count, 2)
        self.assertEqual(mock.call_count, len(result["trace"]))
        self.assertEqual(contexts[0], [])
        self.assertTrue(all(contexts[1:]))
        self.assertLessEqual(result["judgments"], 60)
        for row in result["trace"][1:]:
            for query in row["keyword_queries"]:
                parent = alternative.records[query["parent"]]
                self.assertIn(query["term"], parent["title"] + "\n" + parent["text"])
                self.assertGreater(query["seed_weight"], 0)

    def test_failure_after_partial_jev_scoring_restarts_the_algorithm(self):
        """A failed expansion returns the established algorithm's citations with a visible reason."""
        alternative = open_search(self.root, "demo", judge="jev")
        self.addCleanup(alternative.close)
        count = 0

        def fail_later(question, candidates, records, retained_ids, **options):
            nonlocal count
            count += 1
            if count == 2:
                raise JevScoringError("timeout", "Test scoring timeout")
            return dict.fromkeys((hit["id"] for hit in candidates), 0.8), {}

        with patch.object(alternative.evidence_judge, "score", side_effect=fail_later):
            result = alternative.ask(CHILD_SEAT, stop_policy="budget")
        baseline = self.reader.ask(CHILD_SEAT)
        self.assertEqual(result["citations"], baseline["citations"])
        self.assertEqual(result["effective_judge"], "rules")
        self.assertEqual(result["requested_judge"], "jev")
        self.assertTrue(result["degraded"])
        self.assertEqual((result["degradation_reason"], result["failed_round"]), ("timeout", 1))
        self.assertEqual(len(result["failed_judge_trace"]), 2)
        self.assertIn("judgments", result["failed_judge_trace"][0])

    def test_first_round_failures_are_explicit_and_fast_routes_skip_the_model(self):
        """Service failures differ from successful station lookup and real-time routing."""
        alternative = open_search(self.root, "demo", judge="jev")
        self.addCleanup(alternative.close)
        for reason in ("missing_option_logprobs", "service_unavailable"):
            with self.subTest(reason=reason), patch.object(
                alternative.evidence_judge, "score", side_effect=JevScoringError(reason, "Test failure"),
            ):
                result = alternative.ask(CHILD_SEAT)
            self.assertTrue(result["degraded"])
            self.assertEqual(result["degradation_reason"], reason)
            self.assertEqual(result["failed_round"], 0)
            self.assertEqual(result["citations"], self.reader.ask(CHILD_SEAT)["citations"])
        with patch.object(alternative.evidence_judge, "score") as mock:
            station = alternative.ask("广州南的电报码")
            live = alternative.ask("今天这趟车晚点多少分钟？")
        mock.assert_not_called()
        self.assertFalse(station["scoring_applied"])
        self.assertFalse(live["scoring_applied"])

    def test_scores_do_not_declare_a_topic_complete(self):
        """Uniform scores cannot invoke a topic-specific stop or select fixed answer witnesses."""
        alternative = open_search(self.root, "demo", judge="jev")
        self.addCleanup(alternative.close)

        def low(question, candidates, records, retained_ids, **options):
            return {hit["id"]: 0.1 for hit in candidates}, {}

        with patch.object(alternative.evidence_judge, "score", side_effect=low) as mock:
            result = alternative.ask(CHILD_SEAT)
        self.assertGreater(mock.call_count, 1)
        self.assertEqual(result["coverage"], "unverified")
        self.assertNotIn("covered_facts", result)
        self.assertNotIn("completion_check", result)
        self.assertEqual(result["answer_completeness"], "not_inferred_from_retrieval_stop")

    def test_sag2_does_not_narrow_initial_candidates_to_a_topic_whitelist(self):
        """The same metadata-eligible BM25 candidates reach either scoring backend."""
        alternative = open_search(self.root, "demo", judge="jev")
        self.addCleanup(alternative.close)
        initial = self.reader.ask(LINKED_REFUND)["trace"][0]["candidates"]
        calls = []

        def score(question, candidates, records, retained_ids, **options):
            calls.append([hit["id"] for hit in candidates])
            return {hit["id"]: 0.2 for hit in candidates}, {}

        with patch.object(alternative.evidence_judge, "score", side_effect=score):
            result = alternative.ask(LINKED_REFUND)
        self.assertEqual(calls[0], [hit["id"] for hit in initial])
        self.assertNotIn("retrieval_constraints", result)
        self.assertLessEqual(len(result["citations"]), 5)

    def test_live_status_is_distinct_from_policy_and_mixed_queries(self):
        """A live question never turns a static clause into a real-time claim."""
        policy = self.reader.ask("车晚点多久还能退票？")
        self.assertIsNone(policy.get("tool_request"))
        live = self.reader.ask("今天这趟火车晚点多久？")
        self.assertEqual(live["action"], "requires_tool")
        self.assertEqual(live["citations"], [])
        mixed = self.reader.ask("这趟车晚点多少分钟？" + LINKED_REFUND)
        self.assertEqual(mixed["tool_request"], "live_railway_information")
        self.assertIn("第五十一条", self.articles(mixed))

    def test_clarification_keeps_evidence_and_checks_conditions_in_order(self):
        """One call returns the supporting clause and the next unresolved fact."""
        question = "第一趟停运，联程票一起退能免退票费吗？"
        first = self.reader.ask(question)
        self.assertEqual((first["action"], first["missing_context"]),
                         ("ask_clarification", ["bought_before_disruption_notice"]))
        self.assertEqual(self.articles(first), ["第五十二条"])
        second = self.reader.ask(question, context={"bought_before_disruption_notice": True})
        self.assertEqual(second["missing_context"], ["linked_train_departed"])
        complete = self.reader.ask(question, context={"bought_before_disruption_notice": True,
                                                     "linked_train_departed": False})
        self.assertEqual(complete["missing_context"], [])
        conflict = self.reader.ask("前车晚点，联程票在公告后买的，可以一起退吗？",
                                   context={"bought_before_disruption_notice": True})
        self.assertEqual(conflict["context_conflicts"], ["bought_before_disruption_notice"])
        self.assertEqual(conflict["action"], "ask_clarification")

    def test_scope_and_station_queries_do_not_overclaim(self):
        """Resolve exact station requests and separate foreign policy from domestic text."""
        exact = self.reader.ask("广州南和深圳北的车站代码")
        self.assertEqual({cite["evidence_id"] for cite in exact["citations"]}, {"STATION-IZQ", "STATION-IOQ"})
        self.assertEqual(self.reader.ask("车站缩写 bj")["action"], "ask_clarification")
        cross = self.reader.ask("用港币能在内地购买跨境高铁票吗？")
        self.assertTrue(cross["citations"])
        self.assertTrue(all(cite["scope"] == "cross_border_rail" for cite in cross["citations"]))
        self.assertEqual(self.reader.ask("国际列车怎么改签？")["action"], "refuse_unsupported")
        self.assertEqual(self.reader.ask(LINKED_REFUND, as_of="2025-12-11")["action"], "request_policy_review")

    def test_sample_remains_queryable_without_changing_default(self):
        """A legacy regression publishes a version only; the default pointer stays full."""
        for directory in ("data", "knowledge", "retrieval"):
            shutil.copytree(ROOT / directory, self.root / directory, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("external"))
        run = run_pipeline(self.root, "sample-regression", sample=True)
        published = run["stages"]["publish"]
        self.assertFalse(published["activated"])
        pointer = load(self.root / "runtime/releases/current-demo.json")
        self.assertEqual(pointer["release_id"], self.publication["release_id"])
        sample = open_search(self.root, "demo", published["release_id"])
        self.addCleanup(sample.close)
        self.assertEqual(len(sample.bundle["faqs"]), 26)

    def test_customer_snapshot_cannot_be_used_as_production(self):
        """Default callers still require an explicitly approved production release."""
        self.assertEqual(parser().parse_args(["ask", LINKED_REFUND]).channel, "production")
        with self.assertRaisesRegex(ValueError, "No production release"):
            open_search(self.root)
        review_path = self.root / "review.json"
        write(review_path, {"decision": "TEST-ONLY"})
        with self.assertRaisesRegex(ValueError, "demo only"):
            run_pipeline(self.root, "customer-production-guard", "production", review_path)
