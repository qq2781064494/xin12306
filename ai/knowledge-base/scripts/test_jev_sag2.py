"""Check the decision protocol and unlinked multi-hop retrieval without a live model."""

from __future__ import annotations

import json
import tempfile
import unittest
from http.client import RemoteDisconnected
from pathlib import Path
from unittest.mock import patch

from kb_jev import JevConfig, JevEvidenceJudge, JevScoringError, option_probability
from kb_retrieval import BM25Index
from kb_sag2 import AlgorithmEvidenceJudge, SAG2Search, rank_diverse


def response(*tokens):
    """Represent the exact first-token logprobs returned by oMLX's chat endpoint."""
    return {"choices": [{"logprobs": {"content": [{"top_logprobs": [
        {"token": token, "logprob": value} for token, value in tokens
    ]}]}}]}


class DecisionProtocolTest(unittest.TestCase):
    """Missing options, invalid numbers and prompt confusion must not become successful scores."""

    def test_option_probabilities_are_stable_and_both_must_be_real(self):
        probability, logits = option_probability(response((" A", -1000), ("B", -1001)))
        self.assertAlmostEqual(probability, 0.7310585786)
        self.assertEqual(logits["yes"], -1000)
        for bad in (response(("A", -0.1)), {}, response(("A", float("nan")), ("B", -1)),
                    response(("A", -1), ("B", float("-inf")))):
            with self.subTest(response=bad), self.assertRaises(JevScoringError):
                option_probability(bad)

    def test_url_normalization_and_secret_redaction(self):
        first = JevConfig(base_url="http://localhost:8000", api_key="test-secret")
        second = JevConfig(base_url="http://localhost:8000/v1/")
        self.assertEqual(first.endpoint, second.endpoint)
        self.assertNotIn("test-secret", repr(first))
        with self.assertRaises(ValueError):
            JevConfig(base_url="http://username:password@localhost:8000/v1")

    def test_candidate_is_separate_from_context_and_never_compares_with_itself(self):
        judge = JevEvidenceJudge(JevConfig())
        records = {
            "old": {"title": "An old clue", "text": "Nora follows R-17."},
            "new": {"title": "R-17", "text": "R-17 lasts two years."},
        }
        with patch.object(judge, "_post", return_value=response(("A", -0.1), ("B", -2))) as post:
            judge.score("How long is Nora covered?", [{"id": "new"}], records, ["old", "new"])
        prompt = post.call_args.args[0]
        state = json.loads(prompt.split("[State]\n")[1].split("\n\n[Question]")[0])
        candidate = json.loads(prompt.split("[Question]\n")[1].split("\n\n[Options]")[0])
        self.assertEqual([row["id"] for row in state["retained_evidence"]], ["old"])
        self.assertEqual(candidate["candidate_passage"], records["new"]["text"])
        self.assertNotIn("candidate_evidence", state)

    def test_interrupted_connection_has_a_safe_fallback_reason(self):
        """A server that closes mid-request must use the same fallback as an unavailable service."""
        judge = JevEvidenceJudge(JevConfig(api_key="test-secret"))
        with patch.object(judge.opener, "open", side_effect=RemoteDisconnected("private response text")):
            with self.assertRaises(JevScoringError) as caught:
                judge._post("Public source text", 1)
        self.assertEqual(caught.exception.reason, "service_unavailable")
        self.assertNotIn("private response text", str(caught.exception))
        self.assertNotIn("test-secret", str(caught.exception))


class UnlinkedChainTest(unittest.TestCase):
    """The later source need not contain Nora or link back to any earlier source."""

    def engine(self, records):
        """Use real FTS and source records while controlling only model judgments."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "index.sqlite"
        BM25Index.build_documents(path, ((key, row["title"], row["text"]) for key, row in records.items()))
        index = BM25Index(path)
        self.addCleanup(index.close)
        return SAG2Search(index, records, set(records), AlgorithmEvidenceJudge())

    def test_narrow_recall_keeps_parent_and_uses_current_score(self):
        """One new candidate must fit beside its protected parent, even when the parent score falls."""
        records = {
            "product": {"record_type": "official_faq", "title": "Nora warranty", "text": "Nora follows R-17."},
            "policy": {"record_type": "official_faq", "title": "R-17", "text": "R-17 covers two years."},
        }
        engine = self.engine(records)
        initial = engine.index.search("Nora warranty", set(records), 1)

        def score(question, candidates, rows, evidence, **options):
            if not evidence:
                return {"product": 0.9}, {}
            return {hit["id"]: 0.1 if hit["id"] == "product" else 0.2 for hit in candidates}, {}

        with patch.object(engine.judge, "score", side_effect=score):
            selected, trace, _ = engine.run("How long is Nora covered?", "Nora warranty", initial,
                                            set(records), candidate_k=1, max_hops=1)
        self.assertEqual({hit["id"] for hit in selected}, set(records))
        parent = next(hit for hit in trace[1]["judgments"] if hit["id"] == "product")
        self.assertEqual((parent["previous_score"], parent["evidence_score"]), (0.9, 0.1))
        self.assertEqual(trace[1]["protected_bm25_ids"], ["product"])

    def test_bm25_top_five_survive_a_bad_first_model_ranking(self):
        """The protected set comes from BM25, not from the model's preferred five."""
        records = {f"p{i}": {"record_type": "official_faq", "title": f"Nora source {i}",
                             "text": "Nora follows R-17."} for i in range(7)}
        records["target"] = {"record_type": "official_faq", "title": "R-17 duration",
                             "text": "R-17 covers two years."}
        engine = self.engine(records)
        initial = [{"id": f"p{i}", "via": "bm25", "parent": None, "bm25": 7 - i} for i in range(7)]

        def score(question, candidates, rows, evidence, **options):
            return {hit["id"]: 0.1 if hit["id"] in {"p0", "p1"} else 0.8 for hit in candidates}, {}

        with patch.object(engine.judge, "score", side_effect=score):
            _, trace, _ = engine.run("How long is Nora covered?", "Nora", initial, set(records), max_hops=1)
        self.assertEqual(len(trace), 2)
        self.assertTrue({f"p{i}" for i in range(5)} <= set(trace[1]["pool_ids"]))

    def test_scope_filter_precedes_initial_candidate_cutoff(self):
        """An out-of-scope prefix cannot consume the limited evidence slots."""
        records = {key: {"record_type": "official_faq", "title": key, "text": f"Rules about {key}."}
                   for key in ("wrong1", "wrong2", "good1", "good2")}
        engine = self.engine(records)
        hits = [{"id": key, "via": "bm25", "parent": None, "bm25": 1} for key in records]
        with patch.object(engine.judge, "score", side_effect=lambda q, c, r, e, **kw:
                          ({hit["id"]: 0.1 for hit in c}, {})):
            selected, trace, _ = engine.run("Which rules?", "rules", hits, {"good1", "good2"},
                                            candidate_k=2, max_hops=0)
        self.assertEqual(set(trace[0]["pool_ids"]), {"good1", "good2"})
        self.assertEqual({hit["id"] for hit in selected}, {"good1", "good2"})

    def test_dpp_prefers_distinct_evidence_before_an_exact_duplicate(self):
        """Diversity should spend the next slot on a different fact, not repeated wording."""
        records = {
            "a": {"text": "Apples grow on trees."}, "copy": {"text": "Apples grow on trees."},
            "b": {"text": "Passengers submit identity documents."},
        }
        ranked = [{"id": key, "evidence_score": score} for key, score in (("a", 0.9), ("copy", 0.89), ("b", 0.85))]
        self.assertEqual([hit["id"] for hit in rank_diverse(ranked, records, {})][:2], ["a", "b"])

    def test_exact_input_reuse_does_not_hide_a_context_change(self):
        """Changing visible evidence must call JEV again; including the candidate itself must not."""
        records = {key: {"record_type": "official_faq", "title": key, "text": f"Source {key}"}
                   for key in ("a", "b")}
        engine = self.engine(records)
        engine.judge = JevEvidenceJudge(JevConfig())
        pool, cache = [{"id": "a"}], {}
        calls = []

        def score(question, candidates, rows, previous, **options):
            calls.append(list(previous))
            value = 0.1 if "b" in previous else 0.9
            return {"a": value}, {"backend": "omlx", "decisions": [{"id": "a"}], "score_ms": 1}

        with patch.object(engine.judge, "score", side_effect=score):
            first, _ = engine._score_pool("Unseen question", pool, [], {}, None, cache, True)
            same, reused = engine._score_pool("Unseen question", pool, ["a"], {}, None, cache, True)
            changed, _ = engine._score_pool("Unseen question", pool, ["a", "b"], {}, None, cache, True)
        self.assertEqual(calls, [[], ["a", "b"]])
        self.assertEqual(first, same)
        self.assertEqual(reused["reused_score_ids"], ["a"])
        self.assertEqual(changed, {"a": 0.1})

    def test_reference_chain_can_continue_without_root_query_words(self):
        """New references from a bridge remain eligible even when it no longer names the entity."""
        records = {
            "entity": {"record_type": "official_faq", "title": "Vela",
                       "text": "Vela follows policy Z-39.",
                       "references": [{"target": "bridge", "anchor": "Z-39"}]},
            "bridge": {"record_type": "official_faq", "title": "Z-39", "text": "See appendix M-62.",
                       "references": [{"target": "answer", "anchor": "M-62"}]},
            "answer": {"record_type": "official_faq", "title": "M-62", "text": "Coverage lasts seven months."},
        }
        engine = self.engine(records)
        initial = engine.index.search("Vela", set(records), 1)
        with patch.object(engine.judge, "score", side_effect=lambda q, c, r, e, **kw:
                          ({hit["id"]: 0.99 for hit in c}, {})):
            selected, trace, usage = engine.run(
                "How long is Vela covered?", "Vela", initial, set(records),
                candidate_k=1, expand_keywords=False, stop_policy="converged",
            )
        self.assertEqual({hit["id"] for hit in selected}, set(records))
        self.assertEqual(len(trace), 3)
        self.assertEqual(usage["answer_completeness"], "not_inferred_from_retrieval_stop")

    def test_a_new_source_can_supply_a_bridge_without_manual_registration(self):
        """A later release discovers an added document from source text using the unchanged method."""
        records = {
            "item": {"record_type": "official_faq", "title": "Lumen warranty",
                     "text": "Lumen follows Q-91."},
        }
        first = self.engine(records)
        # Publish a second corpus with a new source; no term dictionary or routing rule changes.
        grown = self.engine({
            **records,
            "new-source": {"record_type": "official_faq", "title": "Q-91",
                           "text": "Q-91 provides five years of coverage."},
        })
        outcomes = []
        for engine in (first, grown):
            initial = engine.index.search("Lumen warranty", set(engine.records), 1)
            with patch.object(engine.judge, "score", side_effect=lambda q, c, r, e, **kw:
                              ({hit["id"]: 0.8 for hit in c}, {})):
                selected, _, _ = engine.run(
                    "How long is Lumen covered?", "Lumen warranty", initial, set(engine.records),
                    candidate_k=1, stop_policy="converged",
                )
            outcomes.append({hit["id"] for hit in selected})
        self.assertEqual(outcomes, [{"item"}, {"item", "new-source"}])

    def test_final_round_does_not_pad_the_union_with_unneeded_history(self):
        """The 20-judgment limit is a cap, not a target that must be filled with old passages."""
        records = {
            f"p{i}": {"record_type": "official_faq", "title": f"Nora source {i}",
                      "text": "Nora follows R-17."} for i in range(12)
        }
        records.update({
            "bridge": {"record_type": "official_faq", "title": "R-17", "text": "R-17 follows W-82."},
            "duration": {"record_type": "official_faq", "title": "W-82", "text": "W-82 covers two years."},
        })
        engine = self.engine(records)
        initial = [{"id": f"p{i}", "via": "bm25", "parent": None, "bm25": 12 - i} for i in range(12)]
        with patch.object(engine.judge, "score", side_effect=lambda q, c, r, e, **kw:
                          ({hit["id"]: 0.95 if hit["id"] == "bridge" else 0.8 for hit in c}, {})):
            _, trace, _ = engine.run("How long is Nora covered?", "Nora", initial, set(records))
        self.assertEqual(len(trace), 3)
        for step in trace[1:]:
            union = (set(step["protected_bm25_ids"]) | set(step["carried_seed_ids"])
                     | {hit["id"] for hit in step["candidates"]})
            self.assertLessEqual(set(step["pool_ids"]), union)
        self.assertLess(len(trace[-1]["pool_ids"]), 20)

    def test_two_source_term_hops_keep_the_bridge_chain(self):
        records = {
            "product": {"record_type": "official_faq", "title": "Nora warranty",
                        "text": "Nora follows R-17."},
            "policy": {"record_type": "official_faq", "title": "R-17 policy",
                       "text": "R-17 follows W-82."},
            "duration": {"record_type": "official_faq", "title": "W-82 duration",
                         "text": "W-82 covers two years."},
            "noise": {"record_type": "official_faq", "title": "Shipping",
                      "text": "Shipping takes five days."},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.sqlite"
            BM25Index.build_documents(path, ((key, row["title"], row["text"]) for key, row in records.items()))
            index = BM25Index(path)
            self.addCleanup(index.close)
            initial = index.search("Nora warranty", set(records), 20)
            self.assertEqual([row["id"] for row in initial], ["product"])
            engine = SAG2Search(index, records, set(records), AlgorithmEvidenceJudge())
            # A controlled judge isolates whether retrieval can traverse two unlinked source phrases.
            with patch.object(engine.judge, "score", side_effect=lambda q, c, r, e, **kw:
                              ({hit["id"]: 0.9 for hit in c}, {})):
                selected, trace, usage = engine.run(
                    "How long is Nora's warranty?", "Nora warranty", initial, set(records),
                    stop_policy="converged",
                )
        self.assertEqual([row["id"] for row in selected], ["product", "policy", "duration"])
        self.assertEqual([row["hop"] for row in trace], [0, 1, 2])
        self.assertEqual(trace[1]["keyword_queries"][0]["term"], "R-17")
        self.assertEqual(trace[2]["keyword_queries"][0]["term"], "W-82")
        self.assertLessEqual(usage["judgments"], 60)
