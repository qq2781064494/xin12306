"""Find and score query-time keyword bridges in the frozen evidence corpus."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict

from kb_retrieval import BM25Index, tokens

TERM_QUERY_LIMIT = 4
TERM_HIT_LIMIT = 4
COMMON_TERMS = {
    "旅客", "铁路", "企业", "办理", "规定", "规程", "下列", "有关", "情况", "处理",
    "以下", "应当", "可以", "相关", "使用", "进行", "这个", "是否", "怎么",
    "一张", "一名", "自己", "我的", "这张", "一个", "时候", "能够", "系统", "车票", "订单", "成功",
}
SENTENCES = re.compile(r"[。！？，；：!?,;:\n]+")
TERM_RUNS = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9-]{2,}")


def literal(text: str) -> str:
    """Ignore case and character width when checking an exact source phrase."""
    return unicodedata.normalize("NFKC", text).casefold()


class KeywordExpander:
    """Keep term selection and evidence scoring independent of route-specific rules."""

    def __init__(self, index: BM25Index, records: dict, policy_ids: set[str]):
        self.index = index
        self.records = records
        self.titles = {key: literal(records[key].get("article", records[key]["title"])) for key in policy_ids}
        self.texts = {key: literal(records[key]["text"]) for key in policy_ids}
        self.title_terms = {key: set(tokens(title)) - COMMON_TERMS for key, title in self.titles.items()}
        self.terms = {}
        self.postings = defaultdict(set)
        for key in policy_ids:
            terms = self.title_terms[key] | (set(tokens(self.texts[key])) - COMMON_TERMS)
            self.terms[key] = terms
            for term in terms:
                self.postings[term].add(key)
        self.weights = {term: self._rarity(len(keys)) for term, keys in self.postings.items()}

    def _rarity(self, frequency: int) -> float:
        """Put IDF on a fixed scale so it can be combined with other signals."""
        size = len(self.texts)
        return math.log((size + 1) / (frequency + 1)) / math.log(size + 1)

    def _weight(self, terms: set[str]) -> float:
        return sum(self.weights.get(term, 0) for term in sorted(terms))

    def _phrases(self, parent: str, terms: set[str], *, permissive=False):
        """Take short literal phrases only from passages anchored to the question."""
        record = self.records[parent]
        paragraphs = [record["text"]]
        if record["record_type"] == "official_faq":
            paragraphs.insert(0, record["title"])
        anchored = []
        for sentence in SENTENCES.split("\n".join(paragraphs)):
            matches = terms.intersection(tokens(sentence))
            title_matches = matches & self.title_terms[parent]
            if len(matches) >= 2 or title_matches or any(term.isascii() and len(term) >= 3 for term in matches):
                anchored.append((self._weight(matches), sentence))
            elif permissive:
                # A judged second-hop source may mention only a bridge, not the root entity.
                anchored.append((0.0, sentence))
        anchored.sort(key=lambda pair: -pair[0])
        for _, sentence in anchored[:4]:
            # Match longer contiguous phrases to avoid expanding on isolated Chinese bigrams.
            for run in TERM_RUNS.findall(sentence):
                if run.isascii():
                    yield run
                else:
                    for length in range(4, 7):
                        for start in range(len(run) - length + 1):
                            yield run[start:start + length]

    def _shortlist(self, parents: list[str], question: str, terms: set[str], allowed: set[str],
                   excluded: set[str], *, seed_scores=None, used_terms=frozenset(),
                   permissive=False) -> list[dict]:
        """Prefer specific phrases that occur verbatim in another eligible record."""
        choices = {}
        query = literal(question)
        maximum_seed = max((seed_scores or {}).values(), default=0.0)
        for rank, parent in enumerate(parents):
            anchors = terms & self.title_terms[parent]
            for term in dict.fromkeys(self._phrases(parent, terms, permissive=permissive)):
                phrase = literal(term)
                term_tokens = set(tokens(term)) - COMMON_TERMS
                if (phrase in used_terms or len(term_tokens) < (1 if term.isascii() else 2) or phrase in query
                    or term_tokens.issubset(terms)):
                    continue
                if permissive and not term.isascii() and re.search(r"^[的了地得及或和与在于]|[的地得有在与及]$", term):
                    continue
                if permissive and phrase in {"如何购买", "如何办理", "如何处理", "办理手续", "可以办理", "有关规定"}:
                    continue
                possible = [self.postings.get(token, frozenset()) for token in term_tokens]
                matches = allowed.intersection(*possible)
                matches = {key for key in matches if phrase in self.titles[key] or phrase in self.texts[key]}
                explicit_code = term.isascii() and any(char.isdigit() for char in term)
                eligible = {
                    key for key in matches - excluded
                    if permissive or not anchors or anchors & self.terms[key] or explicit_code
                }
                if not eligible or len(matches) > max(6, len(allowed) // 8):
                    continue
                rarity = self._rarity(len(matches))
                title_match = any(phrase in self.titles[key] for key in eligible)
                question_match = max(
                    self._weight(terms & self.title_terms[key]) for key in eligible
                )
                length = min(len(phrase), 6) / 6
                score = (0.32 * rarity + 0.24 * title_match + 0.12 * length + 0.05 / (rank + 1) +
                         0.17 * min(1.0, question_match) + 0.10 * bool(term_tokens & terms))
                seed_score = (seed_scores or {}).get(parent, 0.0)
                seed_weight = 0.5 + 0.5 * seed_score / maximum_seed if maximum_seed > 0 else 1.0
                frequency = literal(self.records[parent]["text"]).count(phrase)
                if seed_scores is not None:
                    # SAG2 weights source terms by frequency and the judged seed's usefulness.
                    score *= seed_weight * (1 + math.log(max(1, frequency)))
                previous = choices.get(phrase)
                if previous is None or score > previous["priority"]:
                    choices[phrase] = {"term": term, "parent": parent, "allowed": eligible,
                                       "rarity": rarity, "tokens": term_tokens, "priority": score,
                                       "explicit_code": explicit_code, "seed_score": seed_score,
                                       "seed_weight": seed_weight, "term_frequency": frequency,
                                       "document_frequency": len(matches)}
        ranked = sorted(choices.values(), key=lambda item: (-item["priority"], -len(item["term"]), item["term"]))
        chosen = []
        for item in ranked:
            # Adjacent n-grams often represent the same keyword. Keep their search budget shared.
            if any(item["tokens"] <= other["tokens"] or other["tokens"] <= item["tokens"]
                   or item["allowed"] == other["allowed"] for other in chosen):
                continue
            chosen.append(item)
            if len(chosen) == TERM_QUERY_LIMIT:
                break
        return chosen

    def _score(self, hit: dict, term: dict, question_terms: set[str], baseline: set[str],
               best_bm25: float, *, permissive=False) -> dict | None:
        """Score relevance to the question and prior evidence, including evidence novelty."""
        target, parent = hit["id"], term["parent"]
        target_terms = self.terms[target]
        original = question_terms & target_terms
        shared = (self.terms[parent] & target_terms) - term["tokens"]
        title_match = literal(term["term"]) in self.titles[target]
        specificity = term["rarity"]
        exact_code = term["explicit_code"] and specificity >= 0.65
        title_overlap = original & self.title_terms[target]
        # A one-word topical overlap alone should not displace a first-round result.
        standalone_bridge = title_match and specificity >= 0.80 and not (term["tokens"] & question_terms)
        grounded = len(original) >= 2 or standalone_bridge or exact_code
        redundancy = max(
            (len(target_terms & self.terms[key]) / max(1, len(target_terms | self.terms[key]))
             for key in baseline), default=0.0,
        )
        if redundancy >= 0.72 and not permissive:
            return None
        signals = {
            "question_overlap": min(1.0, self._weight(original) / 2.0),
            "question_in_title": min(1.0, self._weight(title_overlap)),
            "parent_overlap": min(1.0, self._weight(shared) / 5.0),
            "term_specificity": specificity,
            "term_in_title": float(title_match),
            "bm25": hit["bm25"] / best_bm25,
            "redundancy": redundancy,
        }
        score = (0.20 * signals["question_overlap"] + 0.18 * signals["question_in_title"] +
                 0.11 * signals["parent_overlap"] +
                 0.18 * specificity + 0.16 * signals["term_in_title"] + 0.17 * signals["bm25"] -
                 0.25 * redundancy)
        return {**hit, "via": "keyword", "parent": parent, "bridge_term": term["term"],
                "score": round(score, 6), "rules_accept": grounded and (score >= 0.52 or exact_code),
                "signals": {key: round(value, 4) for key, value in signals.items()}}

    def candidates(self, parents: list[str], question: str, terms: set[str], allowed: set[str],
                   retained: list[str], candidate_k: int, *, excluded=None,
                   seed_scores=None, used_terms=frozenset(), permissive=False) -> tuple[list[dict], list[dict]]:
        """Retrieve a bounded pool without using the algorithm's acceptance as a JEV gate."""
        results, searches = [], []
        excluded = set(excluded or ()) | set(retained) | set(parents)
        shortlist = self._shortlist(
            parents, question, terms, allowed, excluded, seed_scores=seed_scores,
            used_terms=used_terms, permissive=permissive,
        )
        for term in shortlist:
            hits = self.index.search(term["term"], term["allowed"], min(TERM_HIT_LIMIT, candidate_k))
            searches.append({
                "term": term["term"], "parent": term["parent"], "candidates": len(hits),
                "priority": round(term["priority"], 6), "seed_score": round(term["seed_score"], 6),
                "seed_weight": round(term["seed_weight"], 6), "term_frequency": term["term_frequency"],
                "document_frequency": term["document_frequency"],
            })
            best = max((hit["bm25"] for hit in hits), default=0.0) or 1.0
            for hit in hits:
                candidate = self._score(hit, term, terms, set(retained), best, permissive=permissive)
                if candidate:
                    results.append(candidate)
        results.sort(key=lambda hit: (not hit["rules_accept"], -hit["score"], hit["id"], hit["bridge_term"]))
        # The two SAG2 scorers see the same pool when given the same source seeds.
        unique = {}
        for hit in results:
            unique.setdefault(hit["id"], hit)
        return list(unique.values())[:candidate_k], searches

    def search(self, parents: list[str], question: str, terms: set[str], allowed: set[str],
               retained: list[str], candidate_k: int, *, judge=None,
               original_question: str) -> tuple[list[dict], list[dict], dict]:
        """Build the same evidence pool for either scorer and admit at most one result."""
        results, searches = [], []
        excluded = set(retained) | set(parents)
        for term in self._shortlist(parents, question, terms, allowed, excluded):
            hits = self.index.search(term["term"], term["allowed"], min(TERM_HIT_LIMIT, candidate_k))
            searches.append({"term": term["term"], "parent": term["parent"], "candidates": len(hits)})
            best = max((hit["bm25"] for hit in hits), default=0.0) or 1.0
            for hit in hits:
                candidate = self._score(hit, term, terms, excluded, best)
                if candidate:
                    results.append(candidate)
        results.sort(key=lambda hit: (not hit["rules_accept"], -hit["score"], hit["id"], hit["bridge_term"]))
        # A candidate can match several phrases. Both scorers use its best existing source link.
        candidates = {}
        for hit in results:
            candidates.setdefault(hit["id"], hit)
        pool = list(candidates.values())
        details = {"method": judge.version if judge else "rules", "candidates": pool}
        if judge and pool:
            probabilities, timing = judge.score(original_question, pool, self.records, retained)
            details.update(timing)
            for hit in pool:
                hit["jev_probability"] = round(probabilities[hit["id"]], 6)
            selected = [hit for hit in pool if probabilities[hit["id"]] > 0.5]
            selected.sort(key=lambda hit: -probabilities[hit["id"]])
        else:
            selected = [hit for hit in pool if hit["rules_accept"]]
        details["selected_id"] = selected[0]["id"] if selected else None
        return selected[:1], searches, details


class SAG2KeywordExpander:
    """Use source words, query-context TF-IDF and seed scores without a second acceptance gate."""

    def __init__(self, index: BM25Index, records: dict, policy_ids: set[str], *, statistics=None):
        from kb_lexical import lexical_terms

        self.index, self.records = index, records
        self.normalized_texts = None
        if statistics is not None:
            # Published document statistics are immutable and shared; query state remains per request.
            self.texts, self.counts = statistics.texts, statistics.counts
            self.postings, self.idf = statistics.postings, statistics.idf
            self.normalized_texts = statistics.normalized_texts
            return
        self.texts = {key: records[key].get("article", records[key]["title"]) + "\n" + records[key]["text"]
                      for key in sorted(policy_ids)}
        self.counts = {key: Counter(lexical_terms(text)) for key, text in self.texts.items()}
        self.postings = defaultdict(set)
        for key, terms in self.counts.items():
            for term in terms:
                self.postings[term].add(key)
        total = len(self.texts)
        self.idf = {term: math.log(1 + (total - len(ids) + 0.5) / (len(ids) + 0.5))
                    for term, ids in self.postings.items()}

    def _query_terms(self, question):
        from kb_lexical import lexical_terms
        from kb_retrieval import ALIASES

        normalized_query = question
        for original, replacement in getattr(self.index, "aliases", ALIASES).items():
            normalized_query = normalized_query.replace(original, replacement)
        return set(lexical_terms(question)) | set(lexical_terms(normalized_query))

    def candidates(self, parents, question, allowed, seen, candidate_k, *, seed_scores, used_terms):
        """Interleave per-term matches so one broad expansion cannot consume the entire budget."""
        from kb_lexical import lexical_terms

        query_terms = self._query_terms(question)
        maximum = max(seed_scores.values(), default=0.0)
        ranked_terms = {}
        for parent in parents:
            text = self.texts[parent]
            context_scores = {}
            for sentence in re.split(r"[。！？.!?\n]+", text):
                words = set(lexical_terms(sentence))
                context = sum(self.idf.get(word, 0.0) for word in sorted(words & query_terms))
                for word in words:
                    context_scores[word] = max(context_scores.get(word, 0.0), context)
            weight = 0.5 + 0.5 * seed_scores[parent] / maximum if maximum > 0 else 0.5
            for word, frequency in self.counts[parent].items():
                if word in query_terms or word in used_terms or len(word) < 2 or word.isdigit():
                    continue
                # The published spelling and position must come from this exact source record.
                match = re.search(re.escape(word), text, re.IGNORECASE)
                if match is None:
                    continue
                eligible = (self.postings[word] & allowed) - seen
                eligible = {key for key in eligible if word in (
                    self.normalized_texts[key] if self.normalized_texts is not None else literal(self.texts[key]))}
                if not eligible:
                    continue
                priority = ((1 + math.log(frequency)) * self.idf[word]
                            * (1 + context_scores.get(word, 0.0)) * weight)
                item = {
                    "term": match.group(), "normalized_term": word, "parent": parent,
                    "priority": priority, "seed_score": seed_scores[parent], "seed_weight": weight,
                    "term_frequency": frequency, "document_frequency": len(self.postings[word]),
                    "query_context_score": context_scores.get(word, 0.0), "eligible": eligible,
                }
                if word not in ranked_terms or priority > ranked_terms[word]["priority"]:
                    ranked_terms[word] = item
        chosen = []
        for item in sorted(ranked_terms.values(), key=lambda row: (-row["priority"], row["normalized_term"])):
            if any(item["normalized_term"] in old["normalized_term"]
                   or old["normalized_term"] in item["normalized_term"] for old in chosen):
                continue
            chosen.append(item)
            if len(chosen) == TERM_QUERY_LIMIT:
                break
        searches, lists = [], []
        for item in chosen:
            hits = self.index.search(item["term"], item["eligible"], TERM_HIT_LIMIT)
            searches.append({
                key: round(value, 6) if isinstance(value, float) else value
                for key, value in item.items() if key != "eligible"
            })
            searches[-1].update({"candidates": len(hits), "selected_ids": []})
            lists.append(hits)
        results, unique = [], set()
        for rank in range(TERM_HIT_LIMIT):
            for term_rank, (term, hits, query) in enumerate(zip(chosen, lists, searches), 1):
                if rank >= len(hits) or hits[rank]["id"] in unique:
                    continue
                hit = hits[rank]
                query_overlap = query_terms & self.counts[hit["id"]].keys()
                fraction = len(query_overlap) / max(1, len(query_terms))
                # This lexical score is used by the model-free control only.
                score = min(1.0, 0.3 + 0.5 * fraction + 0.2 / (rank + 1))
                results.append({
                    **hit, "via": "keyword", "parent": term["parent"], "bridge_term": term["term"],
                    "score": score, "rules_accept": bool(query_overlap) or bool(re.search(r"\d", term["term"])),
                    "term_rank": term_rank, "term_hit_rank": rank + 1,
                })
                unique.add(hit["id"])
                query["selected_ids"].append(hit["id"])
                if len(results) == candidate_k:
                    return results, searches
        return results, searches
