"""SQLite BM25 and bounded, evidence-aware multi-hop retrieval without model calls."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Protocol

from kb_core import RUNTIME_VERSION

ALIASES = {"小孩": "儿童", "孩子": "儿童", "发车": "开车", "买票": "购票"}
STOP = {"什么", "怎么", "一个", "需要", "可以", "是否", "这个", "以及", "时候"}


def tokens(text: str, *, aliases=ALIASES) -> list[str]:
    """Presegment Chinese consistently and let FTS5 implement BM25."""
    text = unicodedata.normalize("NFKC", text).lower()
    for original, replacement in aliases.items():
        text = text.replace(original, replacement)
    result = []
    for word in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text):
        parts = [word] if not re.search(r"[\u4e00-\u9fff]", word) else [
            word[i:i + 2] for i in range(max(1, len(word) - 1))
        ]
        result.extend(part for part in parts if part not in STOP)
    return result


class BM25Index:
    """Keep all model-free search inside the SQLite FTS5 implementation."""

    def __init__(self, path: Path, *, aliases=ALIASES, read_only=False):
        # A generic document space can opt out of ticketing vocabulary at build and query time.
        self.aliases = aliases
        self.connection = (sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
                           if read_only else sqlite3.connect(path))
        self.connection.row_factory = sqlite3.Row

    def close(self):
        """Release SQLite handles before publishing or deleting temporary files."""
        self.connection.close()

    @classmethod
    def build(cls, path: Path, bundle: dict, active_ids: list[str]):
        """Index only approved package content; evaluation files are never read."""
        notes = bundle["notes"]
        cls.build_documents(path, (
            (note_id, notes[note_id]["title"], notes[note_id]["body"]) for note_id in sorted(active_ids)
        ))

    @classmethod
    def build_documents(cls, path: Path, documents, *, aliases=ALIASES):
        """Share the same FTS index and Chinese tokenization across release versions."""
        path.parent.mkdir(parents=True, exist_ok=True)
        index = cls(path, aliases=aliases)
        try:
            index.connection.executescript(
                "CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "CREATE VIRTUAL TABLE search USING fts5("
                "id UNINDEXED, title, body, tokenize='unicode61');"
            )
            index.connection.execute(
                "INSERT INTO metadata VALUES('runtime_version', ?)", (RUNTIME_VERSION,)
            )
            index.connection.executemany(
                "INSERT INTO search(id,title,body) VALUES(?,?,?)",
                ((key, " ".join(tokens(title, aliases=aliases)), " ".join(tokens(text, aliases=aliases)))
                 for key, title, text in documents),
            )
            index.connection.commit()
        finally:
            index.close()

    def search(self, query: str, allowed: set[str], limit: int) -> list[dict]:
        """Apply scope and release membership before limiting candidates."""
        terms = list(dict.fromkeys(tokens(query, aliases=self.aliases)))[:80]
        if not terms or not allowed:
            return []
        expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
        # 连接属于当前检索会话。每轮换成当轮允许集合，先过滤再截断；无需为全库 ID 拼接 SQL。
        self.connection.create_function("in_scope", 1, allowed.__contains__)
        rows = self.connection.execute(
            "SELECT id,bm25(search,0,3,1) AS distance FROM search "
            "WHERE search MATCH ? AND in_scope(id) ORDER BY distance,id LIMIT ?",
            (expression, limit),
        ).fetchall()
        return [
            {"id": row["id"], "bm25": -row["distance"], "via": "bm25", "parent": None}
            for row in rows
        ]


class EvidenceJudge(Protocol):
    """A later JEV implementation can satisfy the same evidence interface."""

    version: str

    def score(self, original_question, contract, context, candidates, accepted_evidence, missing_fact_keys):
        """Return decisions and source-backed fact contributions."""
        ...


class RuleEvidenceJudge:
    """Rank evidence with explicit facts, context and source checks."""

    version = "rules-1"

    def __init__(self, bundle: dict, active_ids: set[str], validity=None):
        self.bundle, self.active_ids = bundle, active_ids
        self.validity = validity or {}

    def score(self, original_question, contract, context, candidates, accepted_evidence, missing_fact_keys):
        """Keep the root question and previously accepted evidence on every hop."""
        query_terms = set(tokens(original_question))
        maximum = max((candidate.get("bm25", 0) for candidate in candidates), default=0) or 1
        decisions = []
        required = set(contract["required_fact_keys"])
        for candidate in candidates:
            note = self.bundle["notes"][candidate["id"]]
            decision = {**candidate, "decision": "reject", "facts": [], "reasons": []}
            if note["id"] not in self.active_ids or note["scope"] != contract["scope"]:
                decision["reasons"] = ["outside_release_or_scope"]
                decisions.append(decision)
                continue
            flags = {
                flag for e in note["evidence"]
                for flag in self.bundle["faqs"][e["faq_id"]]["review_flags"]
            }
            if flags - set(self.validity.get(note["id"], {}).get("resolved_flags", [])):
                decision["reasons"] = ["source_requires_policy_review"]
                decisions.append(decision)
                continue
            parent_valid = candidate.get("parent") in accepted_evidence
            if candidate["via"] != "bm25" and not parent_valid:
                decision["reasons"] = ["expansion_parent_not_accepted"]
                decisions.append(decision)
                continue
            terms = set(tokens(note["title"] + "\n" + note["summary"]))
            lexical = len(terms & query_terms) / max(len(query_terms), 1)
            for fact in note.get("facts", []):
                if fact["key"] not in required:
                    continue
                # Unknown conditions never become true through retrieval.
                if any(context.get(key) is not value for key, value in fact.get("when", {}).items()):
                    continue
                faq = self.bundle["faqs"][fact["faq_id"]]
                if fact["quote"] and fact["quote"] in faq["answer"]:
                    decision["facts"].append({**fact, "note_id": note["id"]})
            new_keys = {fact["key"] for fact in decision["facts"]} & set(missing_fact_keys)
            bridge = bool(note.get("expansion_terms")) and lexical > 0
            relevant = bool(decision["facts"]) and (lexical > 0 or parent_valid)
            if not relevant and not bridge:
                decision["reasons"] = ["no_supported_task_fact_or_bridge"]
                decisions.append(decision)
                continue
            redundancy = max((
                len(terms & set(tokens(self.bundle["notes"][item]["summary"]))) /
                max(len(terms | set(tokens(self.bundle["notes"][item]["summary"]))), 1)
                for item in accepted_evidence
            ), default=0)
            gain = len(new_keys) / max(len(missing_fact_keys), 1)
            decision.update({
                "decision": "accept" if relevant else "bridge",
                "new_fact_keys": sorted(new_keys),
                "ranking_score": round(
                    0.20 * candidate.get("bm25", 0) / maximum
                    + 0.25 * lexical + 0.30 * gain + 0.15 * parent_valid
                    + 0.10 - 0.15 * redundancy, 6
                ),
                "reasons": ["source_quote_checked", "context_conditions_satisfied"]
                + (["fills_missing_fact"] if new_keys else ["source_grounded_bridge"]),
            })
            decisions.append(decision)
        return sorted(decisions, key=lambda item: (-item.get("ranking_score", -1), item["id"]))


def match_contract(bundle: dict, question: str, contract_id: str | None) -> dict | None:
    """Use declared intent groups, not gold answers or example-note whitelists."""
    if contract_id:
        matches = [item for item in bundle["contracts"] if item["id"] == contract_id]
        if not matches:
            raise ValueError("Unknown task contract")
        return matches[0]
    return next((
        item for item in bundle["contracts"]
        if all(any(word in question for word in group) for group in item["match_all"])
    ), None)


def task_context(contract: dict, question: str, supplied: dict) -> tuple[dict, list[str]]:
    """Infer only explicit phrases and reject contradicting structured inputs."""
    context, conflicts = {}, []
    for slot in contract["context_slots"]:
        if slot in supplied and type(supplied[slot]) is not bool:
            raise ValueError(f"Context slot must be boolean: {slot}")
        patterns = contract.get("context_patterns", {}).get(slot, {})
        # Longer negative phrases take precedence over their positive substrings.
        inferred = None
        if any(term in question for term in patterns.get("false", [])):
            inferred = False
        elif any(term in question for term in patterns.get("true", [])):
            inferred = True
        if slot in supplied:
            context[slot] = supplied[slot]
            if inferred is not None and inferred is not supplied[slot]:
                conflicts.append(slot)
        elif inferred is not None:
            context[slot] = inferred
    return context, conflicts


def route_without_contract(question: str) -> tuple[str | None, str | None]:
    """Distinguish unavailable live data, out-of-scope rules and policy review."""
    if any(word in question for word in ("跨境", "西九龙", "国际列车")):
        return "refuse_unsupported", "cross_border_rules_not_in_seed"
    if any(word in question for word in ("报销凭证", "电子发票", "纸质报销")):
        return "request_policy_review", "receipt_policy_requires_review"
    if any(word in question for word in ("晚点", "还有票", "还有余票", "余票", "现在卖", "目前排", "到账了没有")):
        return "requires_tool", "live_or_private_data_requires_tool"
    return None, None


class Retriever:
    """Retain facts across rounds and expand only from accepted evidence."""

    def __init__(self, bundle: dict, manifest: dict, index_path: Path):
        self.bundle, self.manifest = bundle, manifest
        self.index = BM25Index(index_path)
        self.judge: EvidenceJudge = RuleEvidenceJudge(
            bundle, set(manifest["active_note_ids"]), manifest.get("validity")
        )
        self.active = set(manifest["active_note_ids"])
        self.frequency = Counter(
            term for note in bundle["notes"].values()
            for term in set(tokens(note["summary"]))
        )

    def close(self):
        """The caller owns one read session."""
        self.index.close()

    def _allowed(self, as_of: str, scope: str) -> set[str]:
        """Enforce dates independently of score or lexical similarity."""
        allowed = set()
        for note_id in self.active:
            note = self.bundle["notes"][note_id]
            if note["scope"] != scope:
                continue
            validity = self.manifest.get("validity", {}).get(note_id, {})
            start = validity.get("effective_from") or note.get("effective_from")
            end = validity.get("effective_to") or note.get("effective_to")
            if (start and as_of < start) or (end and as_of > end):
                continue
            allowed.add(note_id)
        return allowed

    def _bridges(self, seeds: list[str], missing: list[str], allowed: set[str], expanded: set[str]):
        """Prefer explicit dependencies, then source-derived lexical bridges."""
        candidates, terms = {}, []
        for parent in seeds:
            if parent in expanded:
                continue
            expanded.add(parent)
            note = self.bundle["notes"][parent]
            for edge in note.get("relations", []):
                target = edge["target"]
                if target in allowed:
                    candidates.setdefault(target, {
                        "id": target, "bm25": 0, "via": "link", "parent": parent,
                        "relation": edge["type"],
                    })
            source = "\n".join(
                self.bundle["faqs"][e["faq_id"]]["answer"] for e in note["evidence"]
            )
            named = re.findall(r"\b[A-Z][A-Z0-9-]{1,}\b", source)
            derived = list(dict.fromkeys([*note.get("expansion_terms", []), *named]))
            if not derived:
                # Rare source words provide a bounded fallback without model calls.
                derived = sorted(set(tokens(source)), key=lambda word: (
                    self.frequency[word], -len(word), word
                ))[:4]
            for term in derived[:4]:
                if term not in source:
                    continue
                terms.append({"term": term, "parent": parent, "missing_fact_keys": missing})
                for hit in self.index.search(term, allowed, 20):
                    candidates.setdefault(hit["id"], {**hit, "via": "term", "parent": parent, "term": term})
        return list(candidates.values())[:60], terms

    def ask(self, question: str, *, context=None, contract_id=None, as_of=None,
            candidate_k=20, seed_k=3, max_hops=2) -> dict:
        """Return evidence, a bounded explanation and the full retrieval trace."""
        if not question.strip() or len(question) > 2000:
            raise ValueError("Question must contain 1 to 2000 characters")
        if not 0 <= max_hops <= 2 or not 1 <= candidate_k <= 100 or not 1 <= seed_k <= 10:
            raise ValueError("Invalid retrieval budget")
        as_of = date.fromisoformat(as_of or self.bundle["as_of"]).isoformat()
        result = {
            "question": question, "as_of": as_of, "release_id": self.manifest["release_id"],
            "channel": self.manifest["channel"], "judge": self.judge.version,
            "policy_status": self.manifest["policy_status"],
            "action": "refuse_unsupported", "answer": "", "citations": [],
            "missing_facts": [], "missing_context": [], "trace": [],
        }
        if self.manifest["channel"] == "demo" and as_of != self.bundle["as_of"]:
            return {**result, "action": "request_policy_review", "stop_reason": "snapshot_date_only"}
        action, reason = route_without_contract(question)
        if action:
            return {**result, "action": action, "stop_reason": reason}
        contract = match_contract(self.bundle, question, contract_id)
        if contract is None:
            allowed = self._allowed(as_of, "ordinary_domestic_rail")
            if not allowed:
                return {**result, "action": "request_policy_review", "stop_reason": "no_valid_notes_for_date"}
            hits = self.index.search(question, allowed, min(candidate_k, 5))
            return {
                **result, "action": "evidence_only" if hits else "refuse_unsupported",
                "stop_reason": "unregistered_task_no_completeness_claim",
                "citations": [self._citation(hit["id"]) for hit in hits],
                "trace": [{"hop": 0, "candidates": hits}],
            }
        result["contract_id"] = contract["id"]
        context, conflicts = task_context(contract, question, context or {})
        result["context"] = context
        missing_context = [slot for slot in contract["context_slots"] if slot not in context]
        if missing_context or conflicts:
            return {
                **result, "action": "ask_clarification", "missing_context": missing_context,
                "context_conflicts": conflicts, "stop_reason": "context_missing_or_conflicting",
            }
        if any(context.get(key) is not value for key, value in contract.get("applicability", {}).items()):
            return {**result, "stop_reason": "outside_task_applicability"}
        allowed = self._allowed(as_of, contract["scope"])
        if not allowed:
            return {**result, "action": "request_policy_review", "stop_reason": "no_valid_notes_for_date"}
        # Every concept is searchable; eligible_note_ids is not used as a whitelist.
        concepts = {item for item in allowed if self.bundle["notes"][item]["kind"] == "concept"}
        frontier = self.index.search(question, concepts, candidate_k)
        accepted, facts, expanded = {}, {}, set()
        missing = list(contract["required_fact_keys"])
        stop = "no_candidates"
        for hop in range(max_hops + 1):
            if not frontier:
                break
            decisions = self.judge.score(question, contract, context, frontier, accepted, missing)
            before = set(facts)
            conflict = False
            for decision in decisions:
                if decision["decision"] not in {"accept", "bridge"}:
                    continue
                for fact in decision["facts"]:
                    existing = facts.get(fact["key"])
                    if existing and (existing["text"], existing.get("terminal", False)) != (
                        fact["text"], fact.get("terminal", False)
                    ):
                        conflict = True
                    else:
                        facts[fact["key"]] = fact
                accepted[decision["id"]] = decision
            missing = [key for key in contract["required_fact_keys"] if key not in facts]
            trace = {
                "hop": hop, "original_question": question, "decisions": decisions,
                "covered_facts": sorted(facts), "missing_facts": missing,
                "new_facts": sorted(set(facts) - before),
            }
            result["trace"].append(trace)
            if conflict:
                return {**result, "action": "request_policy_review", "stop_reason": "conflicting_facts"}
            terminal = [fact for fact in facts.values() if fact.get("terminal")]
            if terminal:
                facts = {fact["key"]: fact for fact in terminal}
                missing, stop = [], "terminal_rule"
                break
            if not missing:
                stop = "required_facts_complete"
                break
            if hop == max_hops:
                stop = "hop_limit"
                break
            seeds = [
                item["id"] for item in decisions
                if item["decision"] in {"accept", "bridge"} and item["id"] not in expanded
            ][:seed_k]
            frontier, terms = self._bridges(seeds, missing, concepts, expanded)
            frontier = [item for item in frontier if item["id"] not in accepted]
            trace["expansion_terms"] = terms
            if not frontier:
                stop = "no_new_candidates"
                break
        result.update({"missing_facts": missing, "stop_reason": stop})
        note_ids = []

        def include_parents(note_id):
            """A bridge is part of the evidence chain even if it is not a final fact."""
            if note_id in note_ids:
                return
            parent = accepted.get(note_id, {}).get("parent")
            if parent:
                include_parents(parent)
            note_ids.append(note_id)

        for fact in facts.values():
            include_parents(fact["note_id"])
        result["citations"] = [
            self._citation(note_id, [fact for fact in facts.values() if fact["note_id"] == note_id])
            for note_id in note_ids
        ]
        result["facts"] = facts
        if not missing:
            result["action"] = "answer_from_evidence"
            result["answer"] = "\n".join(fact["text"] for fact in facts.values())
        if self.manifest["channel"] == "demo":
            result["notice"] = "离线草稿证据演示，未完成现行政策业务审核。"
        return result

    def _citation(self, note_id: str, facts=None) -> dict:
        """Return actual source locations and boundaries with each accepted note."""
        note = self.bundle["notes"][note_id]
        evidence_refs = facts if facts else note["evidence"]
        return {
            "note_id": note_id, "title": note["title"], "boundaries": note["boundaries"],
            "open_claims": note["open_claims"],
            "sources": [{
                "faq_id": evidence["faq_id"], "quote": evidence["quote"],
                "url": self.bundle["faqs"][evidence["faq_id"]]["source_url"],
                "locator": self.bundle["faqs"][evidence["faq_id"]]["source_locator"],
            } for evidence in evidence_refs],
        }
