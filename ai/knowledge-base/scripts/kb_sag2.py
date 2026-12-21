"""Run a bounded SAG2 evidence loop with either JEV or an algorithm control."""

from __future__ import annotations

import math
from time import perf_counter

from kb_jev import JevEvidenceJudge, JevScoringError
from kb_keywords import SAG2KeywordExpander
from kb_lexical import feature_counts

SEED_LIMIT = 3
EVIDENCE_LIMIT = 5
ROUND_LIMIT = 20
JUDGMENT_LIMIT = 60
RETRIEVAL_VERSION = "sag2-local-v4-generic"


def rank_diverse(candidates, records, idf):
    """Adapt SAG2's greedy DPP ordering; see references/SAG2-DPP-LICENSE.txt."""
    vectors = []
    for hit in candidates:
        counts = feature_counts(records[hit["id"]]["text"])
        vector = {term: (1 + math.log(count)) * idf.get(term, 1.0) for term, count in counts.items()}
        norm = math.sqrt(sum(value * value for value in vector.values())) or 1.0
        vectors.append({term: value / norm for term, value in vector.items()})
    scores = [hit["evidence_score"] for hit in candidates]
    if not scores:
        return []
    kernel = [[scores[i] * scores[j] * sum(value * vectors[j].get(term, 0.0)
                                          for term, value in vectors[i].items())
               for j in range(len(candidates))] for i in range(len(candidates))]
    residuals = [score * score for score in scores]
    for i, value in enumerate(residuals):
        kernel[i][i] = value
    tolerance = len(candidates) * math.ulp(max(residuals))
    coefficients, remaining, order = [[] for _ in candidates], list(range(len(candidates))), []
    while remaining:
        winner = max(remaining, key=lambda i: residuals[i])
        if residuals[winner] <= tolerance:
            order.extend(remaining)
            break
        order.append(winner)
        remaining.remove(winner)
        denominator = math.sqrt(residuals[winner])
        for i in remaining:
            projection = (kernel[winner][i] - sum(a * b for a, b in zip(coefficients[winner], coefficients[i]))) / denominator
            coefficients[i].append(projection)
            residuals[i] = max(0.0, residuals[i] - projection * projection)
    return [candidates[i] for i in order]


class AlgorithmEvidenceJudge:
    """Provide a model-free control for the exact same expansion mechanism."""

    version = "sag2-evidence-rules-v1"

    def score(self, question, candidates, records, retained_ids, *, context=None, deadline=None):
        """Use lexical relevance and source bridges, never benchmark answers."""
        maximum = max((hit.get("bm25", 0) for hit in candidates if hit["via"] == "bm25"), default=0) or 1
        scores = {}
        for hit in candidates:
            if hit["via"] == "keyword":
                score = 0.55 + 0.35 * hit["score"] if hit.get("rules_accept") else 0.25 * hit.get("score", 0)
            elif hit["via"] in {"article_ref", "concept_ref"}:
                score = 0.90 if hit["parent"] in retained_ids else 0.25
            else:
                score = 0.51 + 0.49 * hit.get("bm25", 0) / maximum
            scores[hit["id"]] = min(1.0, max(0.0, score))
        return scores, {"backend": "algorithm", "candidate_count": len(candidates)}

    def close(self):
        """No model or network resource belongs to the algorithm scorer."""


class SAG2Search:
    """Retain context, derive literal terms and judge every cumulative candidate pool."""

    def __init__(self, index, records, policy_ids, judge, *, diversify=True):
        self.index, self.records, self.policy_ids, self.judge = index, records, policy_ids, judge
        self.diversify = diversify
        self.keywords = None

    @staticmethod
    def _rank(hits):
        """Use stable retrieval rank to resolve equal decision scores across searches."""
        return sorted(hits, key=lambda hit: (-hit["evidence_score"], -hit.get("fusion_score", 0), hit["id"]))

    def _references(self, seeds, allowed, seen):
        """Follow only same-release references grounded in the selected parent."""
        targets = {}
        for parent in seeds:
            record = self.records[parent["id"]]
            for link in record.get("references", []):
                target = link["target"]
                if target not in allowed or target in seen or target in targets:
                    continue
                # A later bridge may not mention any root-query word; the judge still evaluates it.
                targets[target] = {
                    "id": target, "via": link.get("via", "article_ref"),
                    "parent": parent["id"], "anchor": link["anchor"],
                }
        return list(targets.values())

    def _select(self, ranked, history, allowed=None):
        """Apply hard scope before DPP and truncation, then retain eligible bridge parents."""
        eligible = [hit for hit in ranked if allowed is None or hit["id"] in allowed]
        idf = self.keywords.idf if self.keywords else {}
        # Document spaces can use purely lexical ranks without computing the DPP feature vectors.
        ordered = rank_diverse(eligible[:10], self.records, idf) + eligible[10:] if self.diversify else eligible
        selected, ids = [], set()
        for hit in ordered:
            chain, cursor, chain_ids = [], hit, set()
            while cursor and cursor["id"] not in ids and cursor["id"] not in chain_ids:
                if allowed is not None and cursor["id"] not in allowed:
                    break
                chain.append(cursor)
                chain_ids.add(cursor["id"])
                cursor = history.get(cursor.get("parent"))
            chain.reverse()
            if len(selected) + len(chain) > EVIDENCE_LIMIT:
                continue
            for item in chain:
                selected.append(item)
                ids.add(item["id"])
            if len(selected) == EVIDENCE_LIMIT:
                break
        return selected

    def _score_pool(self, question, pool, previous_ids, context, deadline, cache, reuse):
        """Reuse only identical JEV inputs inside this query; changed context always scores again."""
        # Question, user context, records, model and prompt stay fixed for the lifetime of this cache.
        # The adapter excludes the candidate from the ordered evidence context, so the key does too.
        keys = {hit["id"]: (hit["id"], tuple(key for key in previous_ids if key != hit["id"]))
                for hit in pool}
        enabled = reuse and isinstance(self.judge, JevEvidenceJudge)
        needed = [hit for hit in pool if not enabled or keys[hit["id"]] not in cache]
        reused = [hit["id"] for hit in pool if enabled and keys[hit["id"]] in cache]
        if needed:
            scores, details = self.judge.score(
                question, needed, self.records, previous_ids, context=context, deadline=deadline,
            )
            if set(scores) != {hit["id"] for hit in needed} or any(
                type(value) not in {int, float} or not math.isfinite(value) or not 0 <= value <= 1
                for value in scores.values()
            ):
                raise JevScoringError("invalid_scores", "Evidence scorer returned missing or invalid scores")
            if enabled:
                cache.update({keys[key]: value for key, value in scores.items()})
        else:
            scores, details = {}, {"backend": "omlx", "decisions": [], "score_ms": 0}
        return {**{key: cache[keys[key]] for key in reused}, **scores}, {
            **details, "candidate_count": len(pool), "fresh_candidate_count": len(needed),
            "reused_score_ids": reused,
        }

    def run(self, question, query, initial, allowed, *, context=None, candidate_k=20,
            max_hops=2, expand_keywords=True, stop_policy="converged"):
        """Return selected originals, complete per-round judgments and a concrete stop."""
        started = perf_counter()
        timeout = getattr(getattr(self.judge, "config", None), "query_timeout_seconds", 120.0)
        deadline = started + timeout
        if stop_policy not in {"budget", "converged"}:
            raise ValueError("Unknown SAG2 stopping policy")
        incoming_limit = min(candidate_k, ROUND_LIMIT)
        eligible_initial = [hit for hit in initial if hit["id"] in allowed]
        pending = [{**hit, "fusion_score": 1 / (61 + rank)}
                   for rank, hit in enumerate(eligible_initial[:incoming_limit])]
        protected = {hit["id"]: hit for hit in pending[:EVIDENCE_LIMIT]}
        retained, latest, carried = [], {}, {}
        seen, expanded, used_terms = set(), set(), set()
        trace, count, stop = [], 0, "max_hops"
        queries, score_cache, signatures = [], {}, set()
        if self.keywords is None:
            self.keywords = SAG2KeywordExpander(self.index, self.records, self.policy_ids)
        for hop in range(max_hops + 1):
            if hop == 0:
                pool, previous_ids = pending, []
            else:
                # Protected BM25 originals and every carried seed survive before new hits are limited.
                mandatory = {key: latest.get(key, hit) for key, hit in {**protected, **carried}.items()}
                mandatory = {key: hit for key, hit in mandatory.items() if key in allowed}
                capacity = min(ROUND_LIMIT, JUDGMENT_LIMIT - count)
                if len(mandatory) >= capacity:
                    stop = "judgment_budget_preserves_history"
                    break
                incoming = [hit for hit in pending if hit["id"] not in mandatory]
                pool = list(mandatory.values()) + incoming[:capacity - len(mandatory)]
                if hop == 2:
                    # SAG2 preserves the union's size; a budget cap never creates extra history slots.
                    previous_ids = [hit["id"] for hit in retained[:10]]
                else:
                    previous_ids = list(dict.fromkeys([*carried, *(hit["id"] for hit in pending[:SEED_LIMIT])]))
            pool = pool[:min(ROUND_LIMIT, JUDGMENT_LIMIT - count)]
            if not pool:
                stop = "judgment_budget" if count >= JUDGMENT_LIMIT else "no_new_candidates"
                break
            signature = (tuple(hit["id"] for hit in pool), tuple(previous_ids))
            if stop_policy == "converged" and signature in signatures:
                stop = "unchanged_pool_and_context"
                break
            signatures.add(signature)
            row = {
                "hop": hop, "stage": "bm25" if hop == 0 else "expansion",
                "original_question": question, "candidates": pending,
                "context_evidence_ids": previous_ids, "keyword_queries": queries,
                "judge": self.judge.version,
                "protected_bm25_ids": list(protected), "carried_seed_ids": list(carried),
                "pool_ids": [hit["id"] for hit in pool],
                "retrieved_not_scored_ids": [hit["id"] for hit in pending
                                            if hit["id"] not in {item["id"] for item in pool}],
            }
            trace.append(row)
            try:
                scores, details = self._score_pool(
                    question, pool, previous_ids, context or {}, deadline, score_cache,
                    reuse=stop_policy == "converged",
                )
            except JevScoringError as error:
                row["scoring"] = error.details
                row["error"] = {"reason": error.reason, "message": str(error)}
                error.details = {"failed_round": hop, "trace": trace, "judgments_completed": count,
                                 "failed_scoring": error.details}
                raise
            count += len(pool)
            seen.update(hit["id"] for hit in pool)
            judged = []
            for hit in pool:
                score = scores[hit["id"]]
                prior = latest.get(hit["id"], {}).get("evidence_score")
                # A score ranks evidence; it is not a calibrated acceptance test for this corpus.
                judged.append({
                    **hit, "round_score": score, "evidence_score": score,
                    "previous_score": prior, "decision": "ranked",
                })
            row["judgments"], row["scoring"] = judged, details
            latest.update({hit["id"]: hit for hit in judged})
            retained = self._rank(judged)
            seeds = [hit for hit in retained if hit["id"] not in expanded][:SEED_LIMIT]
            row["seed_ids"] = [hit["id"] for hit in seeds]
            row["retained_ids"] = [hit["id"] for hit in retained]
            if hop == max_hops:
                stop = "max_hops"
                break
            if not seeds:
                stop = "no_expandable_seeds"
                break
            expanded.update(hit["id"] for hit in seeds)
            carried.update({hit["id"]: hit for hit in seeds})
            incoming = self._references(seeds, allowed, seen)
            queries = []
            if expand_keywords:
                keyword_hits, queries = self.keywords.candidates(
                    [hit["id"] for hit in seeds], query, allowed, seen, incoming_limit,
                    seed_scores={hit["id"]: hit["evidence_score"] for hit in seeds}, used_terms=used_terms,
                )
                used_terms.update(item["normalized_term"] for item in queries)
                incoming.extend(keyword_hits)
            unique = {}
            for hit in incoming:
                unique.setdefault(hit["id"], {**hit, "fusion_score": 1 / (61 + len(unique))})
            pending = list(unique.values())[:incoming_limit]
            row["frontier"] = {
                "inspected_seed_ids": [hit["id"] for hit in seeds],
                "new_candidate_ids": [hit["id"] for hit in pending],
                "remaining_unexpanded_ids": [hit["id"] for hit in retained if hit["id"] not in expanded],
                "new_term_count": len(queries),
            }
            if not pending:
                stop = "no_new_candidates_from_seeds" if queries else "no_new_terms_or_references"
                row["expansion_queries"] = queries
                break
        selected = self._select(retained, latest, allowed)
        if trace:
            trace[-1]["stop_reason"] = stop
        return selected, trace, {
            "retrieval_stop_reason": stop, "judgments": count,
            "retrieval_elapsed_ms": round((perf_counter() - started) * 1000, 3),
            "retrieval_version": RETRIEVAL_VERSION, "stop_policy": stop_policy,
            "reused_judgments": sum(len(row.get("scoring", {}).get("reused_score_ids", [])) for row in trace),
            "answer_completeness": "not_inferred_from_retrieval_stop",
        }
