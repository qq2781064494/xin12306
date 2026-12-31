"""Search the customer-service release with bounded, source-backed expansion."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import date
from functools import cached_property
from pathlib import Path
from time import perf_counter

from kb_jev import JevScoringError
from kb_keywords import COMMON_TERMS, KeywordExpander
from kb_retrieval import BM25Index, tokens
from kb_sag2 import AlgorithmEvidenceJudge, SAG2Search

RESULT_LIMIT = 5
STATION_CUE = re.compile(r"电报码|电报代号|车站代码|站点代码|站名|拼音|缩写|简称|哪个站|哪一站|哪个站点|哪个城市|哪个市")
CROSS_BORDER = re.compile(r"跨境|西九龙|西九龍|广深港|香港(?:段|高铁)|香港.{0,12}内地|内地.{0,12}香港")
OUTSIDE_SCOPE = re.compile(r"国际列车|国际联运|中老铁路|中越铁路|中蒙铁路|中俄铁路")
LIVE = re.compile(
    r"(?:是否|有没有|有没|会不会)晚点|晚点(?:了)?[吗没]|"
    r"余票|还有票|票卖完了吗|兑现了[吗没]|(?:到账|退到)[了没吗]"
)
LIVE_DELAY = re.compile(r"晚点.{0,8}(?:几分钟|多久|多少|到哪|严重吗)")
REFUND_AFTER_DELAY = re.compile(r"晚点.{0,10}(?:退票|还(?:能|可以)退|办退)")
POLICY = re.compile(r"怎么办|怎么(?:退|改签|买|办|开具)|规定|规则|流程|限制|例外|区别|"
                    r"退票|改签|报销|发票|售票窗口|手续费|免费|能(?:不|否).*退|可(?:以|不可以).*退")
POLICY_INTENT = re.compile(r"怎么办|(?:怎么|如何)(?:退|改签|买|办|开具)|规定|规则|流程|限制|例外|区别|"
                           r"手续费|免费|能(?:不|否).*退|可(?:以|不可以).*退")
SEPARATE = re.compile(r"分开|分别|单独|只退|仅退")
TOGETHER = re.compile(r"一起|一并|同时退|两张都退|全部退")
LINKED_TRIP = re.compile(r"联程|接续车票|接续票|接驳票|换乘票")
ELIGIBILITY = re.compile(r"(?:能|可[以否]).{0,16}退|退(?:票)?[吗么]|能免.{0,8}费")
CURRENT_SCOPE = "ordinary_domestic_rail"
ALIASES = {
    "延误": "晚点", "停开": "停运", "取消班次": "停运", "车次取消": "停运",
    "晚发": "晚点", "分开退": "分别办理退票", "单独退": "分别办理退票",
    "不坐了": "取消行程 退票", "行李箱": "行李 携带品", "随身行李": "携带品",
    "学生优惠": "学生优惠票", "开票": "开具电子发票", "忘了密码": "找回密码",
    "坐火车": "乘车", "检票员": "检票 查验", "丢在": "遗失物品", "落在": "遗失物品",
}
WEAK_LINK_TERMS = {"旅客", "办理", "企业", "铁路", "规程", "下列", "有关", "情况", "处理"}


def normalized(text: str) -> str:
    """Normalize user-entered codes and compatibility characters consistently."""
    return unicodedata.normalize("NFKC", text).casefold().strip()


def refund_mode(question: str) -> tuple[str | None, str | None]:
    """Recognize linked-ticket disruption questions from explicit query signals."""
    if "退" not in question or not LINKED_TRIP.search(question):
        return None, None
    events = [event for event in ("晚点", "停运") if event in question]
    if not events:
        return None, None
    separate, together = SEPARATE.search(question), TOGETHER.search(question)
    mode = "together" if together and not separate else "separate" if separate and not together else "both"
    return mode, events[0] if len(events) == 1 else None


def live_request(question: str) -> bool:
    """A late train's live status is distinct from the time limit on refunds."""
    parts = re.split(r"[，。；,;?!？！]", question)
    return any(LIVE.search(part) or (LIVE_DELAY.search(part) and not REFUND_AFTER_DELAY.search(part))
               for part in parts)


def purchase_context(question: str, supplied: dict) -> tuple[bool | None, bool]:
    """Use explicit time statements and report a conflict instead of guessing."""
    key = "bought_before_disruption_notice"
    value = supplied.get(key)
    if key in supplied and type(value) is not bool:
        raise ValueError(f"Context field {key} must be boolean")
    moment = r"(?:公告|(?:信息|消息)?公布|通知)(?:之|以)?"
    explicit = set()
    for statement in re.split(r"[，。；、,;?!？！]", question):
        # Hypotheticals, alternative times and questions do not establish a purchase time.
        if re.search(r"如果|假如|假设|要是|是不是|是否|还是|有的|一张|没买|不是|不在|吗|么", statement):
            continue
        for marker, before in (("前", True), ("后", False)):
            if re.search(moment + marker + r".{0,7}(?:买|购)", statement) or re.search(
                r"(?:买|购).{0,9}" + moment + marker, statement
            ):
                explicit.add(before)
    if len(explicit) > 1 or (explicit and value is not None and value not in explicit):
        return None, True
    return value if value is not None else next(iter(explicit), None), False


def departure_context(question: str, supplied: dict) -> tuple[bool | None, bool]:
    """Distinguish the connecting train's departure from the disrupted first leg."""
    key = "linked_train_departed"
    value = supplied.get(key)
    if key in supplied and type(value) is not bool:
        raise ValueError(f"Context field {key} must be boolean")
    statements = re.split(r"[，。；、,;?!？！]", question)
    prefix = r"(?:后一趟|后一?程|第二[趟程段]|联程车票的后一(?:程|趟))(?:列车|车)?"
    states = set()
    for statement in statements:
        if re.search(r"如果|假如|假设|要是|是不是|是否|还是|吗|么", statement):
            continue
        if re.search(prefix + r"(?:还没|还未|没|未|尚未)开车", statement):
            states.add(False)
        if re.search(prefix + r"(?:已经|早已|已)开车", statement):
            states.add(True)
    if len(states) > 1 or (states and value is not None and value not in states):
        return None, True
    return value if value is not None else next(iter(states), None), False


class CustomerCatalog:
    """Release-only data; no question, SQLite connection, credential or model state."""

    def __init__(self, bundle, manifest):
        self.bundle, self.manifest = bundle, manifest
        self.records = bundle["records"]
        self.sources = {item["source_id"]: item for item in bundle["sources"]}
        self.policy = {key for key, row in self.records.items() if row["record_type"] != "station"}
        self.eligible = defaultdict(set)
        self.station_keys = {field: defaultdict(list) for field in ("name", "telecode", "pinyin", "abbreviation")}
        for key, row in self.records.items():
            if row["record_type"] == "station":
                for field, mapping in self.station_keys.items():
                    if row[field]:
                        mapping[normalized(row[field])].append(key)
            # 本次发布只接受快照当天的查询，按该日期预先筛去不生效的规则。
            elif (row.get("effective_from") or "0000") <= bundle["as_of"] <= (row.get("effective_to") or "9999"):
                self.eligible[row.get("scope", CURRENT_SCOPE)].add(key)
        self.name_lengths = {len(name) for name in self.station_keys["name"] if len(name) > 1}

    @cached_property
    def keywords(self):
        # 第一次需要关键词补查时才建立词项；每次调用都显式传入本次只读索引。
        return KeywordExpander(None, self.records, self.policy)


class CustomerRetriever:
    """Use one release for policy retrieval and structured station lookup."""

    def __init__(self, bundle: dict, manifest: dict, index_path: Path, *, evidence_judge=None, catalog=None):
        self.catalog = catalog or CustomerCatalog(bundle, manifest)
        self.bundle, self.manifest = self.catalog.bundle, self.catalog.manifest
        self.records, self.sources = self.catalog.records, self.catalog.sources
        self.policy, self.station_keys = self.catalog.policy, self.catalog.station_keys
        self.index_path = index_path
        # 显式 open_search 会话可能在首次提问前换工作目录，必须现在绑定已核验的索引。
        if catalog is None:
            self.index = BM25Index(index_path, read_only=True)
        self.evidence_judge = evidence_judge
        self._sag2 = SAG2Search(self.index, self.records, self.policy, evidence_judge) if evidence_judge else None

    @cached_property
    def index(self):
        # 一次性查询中的站点和实时分流不需要全文索引。
        return BM25Index(self.index_path, read_only=True)

    def close(self):
        """Close the index and any local model loaded for this search session."""
        try:
            if self.evidence_judge is not None:
                self.evidence_judge.close()
        finally:
            if "index" in vars(self):
                self.index.close()

    def _stations(self, question: str) -> list[list[str]]:
        """Resolve an exact key or the longest non-overlapping names in a station query."""
        bare = question.strip(" \t\n。，,.？?!！")
        cue = STATION_CUE.search(question)
        keys = self.station_keys
        for field in ("name", "telecode", "pinyin", "abbreviation"):
            for candidate in (bare, bare.removesuffix("站")) if field == "name" else (bare,):
                if candidate in keys[field]:
                    return [sorted(keys[field][candidate])]
        if not cue:
            return []
        latin = tuple(re.findall(r"[a-z]+", question))
        fields = ("abbreviation",) if re.search(r"简称|缩写", question) else ("telecode", "pinyin", "abbreviation")
        direct = []
        for term in latin:
            for field in fields:
                if term in keys[field]:
                    matches = sorted(keys[field][term])
                    if matches not in direct:
                        direct.append(matches)
                    break
        if direct:
            return direct
        # 按站名实际长度查问句子串，不逐站扫描。仍只取每个名字首次出现的位置，同位置先取长名。
        names = {question[i:i + size] for size in self.catalog.name_lengths
                 for i in range(len(question) - size + 1)} & keys["name"].keys()
        spans = sorted((question.find(name), -len(name), name) for name in names)
        seen, end = [], -1
        for start, neg_length, name in spans:
            if start >= end:
                seen.append(sorted(keys["name"][name]))
                end = start - neg_length
        return seen

    def _citation(self, hit: dict) -> dict:
        """Return the original record and a locator bound to its source snapshot."""
        key = hit["id"]
        record = self.records[key]
        kind = record["record_type"]
        locations = {}
        if kind == "official_faq":
            locations = {"faq-" + ref["page_id"]: {"question_number": ref["question_number"],
                         "html_line": ref["answer_html_line"]} for ref in record["sources"]}
        elif kind == "policy_passage":
            locations[record["source_id"]] = {
                "article": record["article"], "char_start": record["char_start"], "char_end": record["char_end"],
            }
        else:
            locations[record["source_ids"][0]] = {"station_row": record["raw_position"], "telecode": record["telecode"]}
        scope = "station_roster" if kind == "station" else record.get("scope", CURRENT_SCOPE)
        citation = {
            "evidence_id": key, "record_type": kind, "title": record["title"], "via": hit["via"],
            "parent": hit["parent"], "effective_from": record.get("effective_from"),
            "effective_to": record.get("effective_to"), "scope": scope,
            "review_status": record.get("review_status", "station_snapshot"),
            "sources": [
                {"source_id": source_id, "url": self.sources[source_id]["url"],
                 "source_sha256": self.sources[source_id]["sha256"],
                 "locator": location, "quote": record["text"]}
                for source_id, location in locations.items()
            ],
        }
        if "bridge_term" in hit:
            citation["bridge_term"] = hit["bridge_term"]
        if "evidence_score" in hit:
            citation["evidence_score"] = round(hit["evidence_score"], 8)
        return citation

    def _expand(self, initial: list[dict], seeds: list[dict], allowed: set[str], mode: str | None,
                question: str, terms: set[str], max_hops: int, candidate_k: int,
                expand_keywords: bool, original_question: str) -> tuple[list[dict], list[dict]]:
        """Follow explicit links first, then try source phrases within the same scope."""
        trace = [{"hop": 0, "candidates": initial}]
        visited = {hit["id"] for hit in seeds}
        retained = [hit["id"] for hit in initial[:RESULT_LIMIT]]
        followed = []
        for hop in range(1, max_hops + 1):
            frontier = []
            for parent in seeds:
                record = self.records[parent["id"]]
                if mode == "together" and "分别办理联程车票退票" in record["text"]:
                    continue
                for link in record.get("references", []):
                    target = link["target"]
                    if target in visited or target not in allowed:
                        continue
                    # A reference in an unrelated paragraph must not displace better matches.
                    if not mode:
                        statements = re.split(r"[。；\n]", record["text"])
                        if not any(link["anchor"] in statement and terms.intersection(tokens(statement))
                                   for statement in statements):
                            continue
                    frontier.append({"id": target, "via": "article_ref", "parent": parent["id"],
                                     "anchor": link["anchor"]})
                    visited.add(target)
                    if len(frontier) == candidate_k:
                        break
                if len(frontier) == candidate_k:
                    break
            keyword_trace = {}
            if not frontier and hop == 1 and expand_keywords and not mode:
                frontier, searches, scoring = self.catalog.keywords.search(
                    [hit["id"] for hit in seeds], question, terms - COMMON_TERMS, allowed,
                    retained, candidate_k, original_question=original_question, index=self.index,
                )
                if searches:
                    keyword_trace = {"keyword_queries": searches, "keyword_scoring": scoring}
                visited.update(hit["id"] for hit in frontier)
            if not frontier:
                if keyword_trace:
                    trace.append({"hop": hop, "candidates": [], **keyword_trace})
                break
            seeds = frontier
            trace.append({"hop": hop, "candidates": seeds, **keyword_trace})
            followed.extend(seeds)
        return followed, trace

    def _refund_context(self, result: dict, question: str, context: dict, mode: str, event: str):
        """Ask for the first unresolved condition without withholding policy evidence."""
        questions = []
        if mode == "together":
            questions.append(("bought_before_disruption_notice", purchase_context,
                              f"联程车票是在{event}信息公布前购买的吗？"))
        if mode == "separate" or event == "停运":
            questions.append(("linked_train_departed", departure_context, "你要退的后续车次已经开车了吗？"))
        confirmed = {}
        for key, resolve, ask in questions:
            known, conflict = resolve(question, context)
            if known is None:
                result.update({"action": "ask_clarification", "stop_reason": "missing_or_conflicting_context",
                               "missing_context": [key], "clarification": ask})
                if conflict:
                    result["context_conflicts"] = [key]
                break
            confirmed[key] = known
            if key == "bought_before_disruption_notice" and not known:
                # Departure cannot change eligibility for the documented announcement exception.
                break
        if confirmed:
            result["context"] = confirmed

    def ask(self, question: str, *, context=None, contract_id=None, as_of=None,
            candidate_k=20, max_hops=2, expand_keywords=True, stop_policy="converged") -> dict:
        """Fall back for the whole query and expose the scorer that actually produced citations."""
        started = perf_counter()
        options = {
            "context": context, "contract_id": contract_id, "as_of": as_of,
            "candidate_k": candidate_k, "max_hops": max_hops, "expand_keywords": expand_keywords,
            "stop_policy": stop_policy,
        }
        requested = (
            "sag2-rules" if isinstance(self.evidence_judge, AlgorithmEvidenceJudge)
            else "jev" if self.evidence_judge else "rules"
        )
        try:
            result = self._ask(question, evidence_judge=self.evidence_judge, **options)
            result.update({"requested_judge": requested, "effective_judge": requested, "degraded": False})
        except JevScoringError as error:
            # Re-run the original query; partial model judgments never masquerade as a successful JEV result.
            result = self._ask(question, evidence_judge=None, **options)
            result.update({
                "requested_judge": requested, "effective_judge": "rules", "degraded": True,
                "degradation_reason": error.reason, "degradation_detail": str(error),
                "failed_round": error.details.get("failed_round"),
                "failed_judge_trace": error.details.get("trace", []),
            })
        if self.evidence_judge and hasattr(self.evidence_judge, "config"):
            result["jev_model"] = self.evidence_judge.config.model
        result["scoring_applied"] = bool(result.get("judgments"))
        result["elapsed_ms"] = round((perf_counter() - started) * 1000, 3)
        return result

    def _ask(self, question: str, *, evidence_judge=None, context=None, contract_id=None, as_of=None,
             candidate_k=20, max_hops=2, expand_keywords=True, stop_policy="converged") -> dict:
        """Return citations and only the next action that this evidence can justify."""
        if not question.strip() or len(question) > 2000:
            raise ValueError("Question must contain 1 to 2000 characters")
        if not 0 <= max_hops <= 2 or not 1 <= candidate_k <= 100:
            raise ValueError("Invalid retrieval budget")
        if stop_policy not in {"budget", "converged"}:
            raise ValueError("Unknown SAG2 stopping policy")
        if contract_id:
            raise ValueError("Named sample contracts are available with a sample release")
        if context is not None and not isinstance(context, dict):
            raise ValueError("Context must be a JSON object")
        as_of = date.fromisoformat(as_of or self.bundle["as_of"]).isoformat()
        judge_name = "bm25-article-rules-v1"
        if evidence_judge:
            judge_name = evidence_judge.version
        elif expand_keywords:
            judge_name = "bm25-article-keyword-rules-v2"
        result = {
            "question": question, "as_of": as_of, "dataset_id": self.bundle["dataset_id"],
            "release_id": self.manifest["release_id"], "channel": self.manifest["channel"],
            "judge": judge_name,
            "policy_status": self.manifest["policy_status"],
            "action": "refuse_unsupported", "citations": [], "answer": "", "missing_context": [],
            "missing_facts": [], "trace": [], "coverage": "unverified",
        }
        if as_of != self.bundle["as_of"]:
            return {**result, "action": "request_policy_review", "stop_reason": "snapshot_date_only"}

        text = normalized(question)
        for alias, replacement in ALIASES.items():
            text = text.replace(alias, replacement)
        if re.search(r"(?:不让(?:我|旅客)?|禁止|拒绝)(?:再次|再)?(?:买票|购票)", text):
            text += " 限制购票 再次购买车票"
        if re.search(r"独自|一个人|单独乘车|自己乘车", text) and re.search(r"孩子|小孩|儿童|周岁", text):
            text += " 儿童 随同成年人 例外"
        mode, event = refund_mode(text)
        is_policy = bool(mode or POLICY.search(text))
        stations = self._stations(normalized(question))
        live = live_request(text)
        if stations and not is_policy and not live:
            station_ids = list(dict.fromkeys(key for group in stations for key in group))
            hits = [{"id": key, "via": "station_key", "parent": None} for key in station_ids[:RESULT_LIMIT]]
            if any(len(group) > 1 for group in stations):
                # Several exact station matches are not interchangeable.
                return {**result, "action": "ask_clarification", "stop_reason": "ambiguous_station",
                        "missing_context": ["station_name"], "clarification": "请提供完整站名或车站电报码。",
                        "station_match_count": len(station_ids), "citations": [self._citation(hit) for hit in hits]}
            return {**result, "action": "answer_from_evidence", "stop_reason": "exact_station_key",
                    "coverage": "verified",
                    "answer": "\n".join(self.records[hit["id"]]["text"] for hit in hits),
                    "citations": [self._citation(hit) for hit in hits]}
        if not stations and STATION_CUE.search(text) and not is_policy and not live:
            return {**result, "action": "ask_clarification", "stop_reason": "station_key_missing_or_unknown",
                    "missing_context": ["station_name"], "clarification": "请提供完整站名或车站电报码。"}
        if live:
            result["tool_request"] = "live_railway_information"
            if not mode and not POLICY_INTENT.search(text):
                return {**result, "action": "requires_tool", "stop_reason": "live_or_private_data_requires_tool"}
        if OUTSIDE_SCOPE.search(text):
            return {**result, "stop_reason": "no_international_rail_policy"}

        scope = "cross_border_rail" if CROSS_BORDER.search(text) else CURRENT_SCOPE
        allowed = self.catalog.eligible.get(scope, frozenset())
        query = text + (" 联程车票 退票" if mode else "")
        hits = self.index.search(query, allowed, candidate_k)
        result["raw_bm25_candidate_ids"] = [hit["id"] for hit in hits]
        if not hits:
            return {**result, "stop_reason": "no_matching_evidence"}
        primary = [
            hit for hit in hits if mode and event
            and self.records[hit["id"]]["record_type"] == "policy_passage"
            and event in self.records[hit["id"]]["text"]
            and "分别办理联程车票退票" in self.records[hit["id"]]["text"]
        ][:1]
        seeds = primary or hits[:3]
        terms = set(tokens(query)) - WEAK_LINK_TERMS
        if evidence_judge:
            selected, trace, usage = self._sag2.run(
                question, query, hits, allowed, context=context, candidate_k=candidate_k,
                max_hops=max_hops, expand_keywords=expand_keywords, stop_policy=stop_policy,
            )
            result.update(usage)
            links = [hit for hit in selected if hit["parent"]]
        else:
            links, trace = self._expand(
                hits, seeds, allowed, mode if primary else None, query, terms,
                max_hops, candidate_k, expand_keywords, question,
            )
            # Keep the established algorithm as the default and as a query-wide fallback.
            used_keywords = any(hit["via"] == "keyword" for hit in links)
            if used_keywords:
                links = links[:RESULT_LIMIT - len(seeds)]
                head = hits[:RESULT_LIMIT - len(links)]
            else:
                head = seeds
            ordered = {}
            for hit in head + links + hits:
                ordered.setdefault(hit["id"], hit)
            selected = list(ordered.values())[:RESULT_LIMIT]
        if primary and not evidence_judge:
            # A linked-ticket query for one event should not surface the other event's policy.
            related = {link["target"] for link in self.records[primary[0]["id"]]["references"]}
            direct = {primary[0]["id"]}
            if mode != "together":
                direct |= related | {hit["id"] for hit in links}
            selected = [hit for hit in selected if hit["id"] in direct]
        result.update({"action": "evidence_only", "stop_reason": "coverage_unverified",
                       "citations": [self._citation(hit) for hit in selected], "trace": trace})
        if not selected:
            return {**result, "action": "refuse_unsupported", "stop_reason": "no_accepted_evidence"}
        if primary and mode in ("both", "separate"):
            expected = {link["target"] for link in self.records[primary[0]["id"]]["references"]}
            missing = expected - {hit["id"] for hit in selected}
            result["missing_facts"] = sorted(missing)
            result["coverage"] = "partial" if missing else "references_complete"
            result["stop_reason"] = "missing_referenced_articles" if missing else "referenced_articles_covered"
        if primary and mode in ("together", "separate") and not result["missing_facts"] and ELIGIBILITY.search(text):
            self._refund_context(result, text, context or {}, mode, event)
        return result
