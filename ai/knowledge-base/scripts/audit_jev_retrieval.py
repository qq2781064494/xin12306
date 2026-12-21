"""Audit saved retrieval decisions and probe one model without changing search defaults."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import statistics
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from kb_core import ROOT, load, write
from kb_customer_search import ALIASES, normalized, refund_mode
from kb_evaluation import evidence_targets
from kb_jev import EVIDENCE_QUESTION, HEADER, JevEvidenceJudge, option_probability

OUTPUT = ROOT / "runtime/reports/jev-audit"
MODEL = Path.home() / ".omlx/models/chaoliangUNSW/Jev-Style-Qwen3.5-2B-Decision-MLX-bf16"
BASELINE = ROOT / "runtime/experiments/sag2-repair-20261212-01/before"


def original_report():
    """Keep the historical diagnosis tied to its original scores, not a later latest report."""
    return load(BASELINE / "runtime/reports/latest-jev-regression.json")


def original_selector(records):
    """Replay the archived selection implementation after the live retrieval method changes."""
    spec = importlib.util.spec_from_file_location("archived_sag2_for_audit", BASELINE / "scripts/kb_sag2.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SAG2Search(None, records, set(), None)


def corpus(report):
    """Read the same immutable originals used by the recorded experiment."""
    return load(ROOT / "runtime/releases" / report["release_id"] / "bundle.json")["records"]


def allowed_final(case, records):
    """Reconstruct the existing linked-ticket filter without reading evidence labels."""
    text = normalized(case["question"])
    for old, new in ALIASES.items():
        text = text.replace(old, new)
    mode, event = refund_mode(text)
    initial = case["jev"]["trace"][0]["candidates"]
    primary = next((
        hit["id"] for hit in initial if mode and event
        and records[hit["id"]]["record_type"] == "policy_passage"
        and event in records[hit["id"]]["text"]
        and "分别办理联程车票退票" in records[hit["id"]]["text"]
    ), None)
    if not primary:
        return None
    permitted = {primary}
    if mode != "together":
        permitted.update(ref["target"] for ref in records[primary].get("references", []))
        permitted.update(cite["evidence_id"] for cite in case["jev"]["citations"] if cite["parent"])
    return permitted


def complete(ids, groups):
    """Use the original source-group metric only for post-hoc measurement."""
    return any(group <= set(ids) for group in groups)


def offline():
    """Hold model calls and candidate pools fixed while isolating final-selection choices."""
    report = original_report()
    records = corpus(report)
    targets = evidence_targets(report["cases"], records)
    selector = original_selector(records)
    counts, cases = Counter(), []
    score_ms = elapsed_ms = calls = repeat_calls = 0
    sticky, lost_protected = [], []
    for case in report["cases"]:
        actual = case["jev"]
        trace = actual["trace"]
        groups = targets[case["id"]]
        if not actual["scoring_applied"] or actual["degraded"]:
            if groups:
                for key in ("current", "no_threshold", "latest", "latest_no_threshold",
                            "filter_before_cutoff", "latest_no_threshold_filter_before",
                            "union_no_threshold", "union_no_threshold_filter_before",
                            "union_latest_no_threshold_filter_before"):
                    counts[key] += complete(actual["cited_ids"], groups)
            continue
        history, all_decisions, scored_ids = {}, {}, set()
        for step in trace:
            decisions = step["judgments"]
            calls += len(decisions)
            repeat_calls += sum(hit["id"] in scored_ids for hit in decisions)
            scored_ids.update(hit["id"] for hit in decisions)
            score_ms += step["scoring"].get("score_ms", 0)
            history.update({hit["id"]: hit for hit in decisions if hit["decision"] == "accept"})
            all_decisions.update({hit["id"]: hit for hit in decisions})
        elapsed_ms += actual["elapsed_ms"]
        last = trace[-1]["judgments"]
        final_ids = {hit["id"] for hit in last}
        for hit in trace[0]["candidates"][:5]:
            if hit["id"] not in final_ids:
                lost_protected.append({"case": case["id"], "id": hit["id"], "title": records[hit["id"]]["title"]})
        for hit in last:
            if hit["round_score"] < 0.5 < hit["evidence_score"]:
                sticky.append({
                    "case": case["id"], "id": hit["id"], "title": records[hit["id"]]["title"],
                    "latest": hit["round_score"], "kept": hit["evidence_score"],
                })
        permitted = allowed_final(case, records)
        variants = {
            "current": (False, True, False, False),
            "no_threshold": (False, False, False, False),
            "latest": (True, True, False, False),
            "latest_no_threshold": (True, False, False, False),
            "filter_before_cutoff": (False, True, True, False),
            "latest_no_threshold_filter_before": (True, False, True, False),
            "union_no_threshold": (False, False, False, True),
            "union_no_threshold_filter_before": (False, False, True, True),
            "union_latest_no_threshold_filter_before": (True, False, True, True),
        }
        outcomes = {}
        for name, (latest, threshold, before, union) in variants.items():
            # Union replays recover already scored records; they do not generate hypothetical new model scores.
            source_pool = list(all_decisions.values()) if union else last
            pool = [{**hit, "evidence_score": hit["round_score"] if latest else hit["evidence_score"]} for hit in source_pool]
            pool = [hit for hit in pool if (not threshold or hit["evidence_score"] > 0.5)
                    and (not before or permitted is None or hit["id"] in permitted)]
            selected = selector._select(selector._rank(pool), history)
            ids = [hit["id"] for hit in selected if permitted is None or hit["id"] in permitted]
            if name == "current" and ids != actual["cited_ids"]:
                raise ValueError(f"Recorded result could not be reproduced: {case['id']}")
            outcomes[name] = {"ids": ids, "complete": complete(ids, groups) if groups else None}
            if groups:
                counts[name] += complete(ids, groups)
        initial = trace[0]["judgments"]
        initial_rank = sorted(initial, key=lambda hit: (-hit["round_score"], -hit["fusion_score"], hit["id"]))
        best_missing = min((group - set(actual["cited_ids"]) for group in groups), key=len, default=set())
        cases.append({
            "id": case["id"], "question": case["question"], "outcomes": outcomes,
            "initial_top5_complete": complete([hit["id"] for hit in initial_rank[:5]], groups) if groups else None,
            "missing": [{
                "id": key, "title": records[key]["title"],
                "scores": [{"hop": step["hop"], "score": hit["round_score"]} for step in trace
                           for hit in step["judgments"] if hit["id"] == key],
                "in_last_pool": key in final_ids,
            } for key in sorted(best_missing)],
        })
    result = {
        "scope": "Fixed recorded scores; final-pool and all-scored-union replays are not fresh end-to-end benchmarks.",
        "source_report": str(BASELINE / "runtime/reports/latest-jev-regression.json"),
        "complete_at_5": dict(counts),
        "scoring_ms": score_ms, "ask_ms": elapsed_ms, "scoring_fraction": score_ms / elapsed_ms,
        "requests": calls, "repeated_candidate_requests": repeat_calls,
        "lost_bm25_top5": lost_protected, "sticky_old_scores": sticky, "cases": cases,
    }
    write(OUTPUT / "offline.json", result)
    print(json.dumps({key: value for key, value in result.items()
                      if key not in {"cases", "lost_bm25_top5", "sticky_old_scores"}}, ensure_ascii=False, indent=2))
    print(f"lost_bm25_top5={len(lost_protected)} sticky_old_scores={len(sticky)}", flush=True)


def probe_examples(report, records):
    """Choose clear positive/negative development examples; labels never enter the prompts."""
    selected = {
        "faq-08": [("RFAQ-05c2931021a95df0", True), ("RFAQ-5aebb2938d81d0fd", False)],
        "policy-05": [("POLICY-d10a2dface66d7d49f3e", True), ("RFAQ-944c9e43ddb92436", False)],
        "policy-07": [("POLICY-ef6551024c04c609a7da", True), ("RFAQ-b0fc942d45a546a8", False)],
        "keyword-01": [("RFAQ-6da3507949ebd368", True), ("RFAQ-e5a1ce2625aa5106", True),
                       ("RFAQ-e553fea47ac2137c", False)],
        "multihop-01": [("POLICY-77281f2353f21a1dba01", True), ("POLICY-1e6155232156a322a1e7", True),
                        ("POLICY-ef6551024c04c609a7da", True), ("POLICY-3d6eb6b5924df64f5a1a", False)],
    }
    questions = {case["id"]: case["question"] for case in report["cases"]}
    return [{"case": case, "question": questions[case], "id": key, "expected_relevant": relevant,
             "record": records[key]} for case, items in selected.items() for key, relevant in items]


def make_prompt(example, variant, retained=()):
    """Keep the publisher's outer template while independently varying inner formatting and labels."""
    state_data = {
        "original_question": example["question"], "user_context": {},
        "retained_evidence": list(retained),
    }
    if example.get("audit_nonce"):
        # A run-local prefix prevents previous benchmark groups from providing exact prompt-cache hits.
        state_data = {"audit_run_id": example["audit_nonce"], **state_data}
    state = json.dumps(state_data, ensure_ascii=False)
    record = example["record"]
    if variant in {"passage_state", "passage_state_labels"}:
        # The v1 publisher's examples put the text to classify in State, not inside Question.
        state = f"Candidate title: {record['title']}\nCandidate passage:\n{record['text']}"
        if retained:
            state += "\n\nOther evidence for context only:\n" + json.dumps(list(retained), ensure_ascii=False)
        question = (
            "Does THIS candidate passage provide evidence to answer the following question? "
            "A restriction or an explicit negative answer is also evidence. "
            "Evaluate the candidate passage itself, not just other evidence.\n"
            f"Original question: {example['question']}"
        )
        options = ("relevant", "irrelevant") if variant.endswith("_labels") else ("yes", "no")
        return state, question, options
    if variant == "current":
        question = json.dumps({"question": EVIDENCE_QUESTION, "candidate_id": example["id"],
                               "candidate_title": record["title"], "candidate_passage": record["text"]},
                              ensure_ascii=False)
    else:
        instruction = EVIDENCE_QUESTION
        if variant == "negative_aware":
            instruction += (
                " A passage explicitly answering NO or describing a prohibition is relevant evidence, "
                "just like an affirmative answer. Judge relevance, not whether the original question's answer is yes."
            )
        if variant == "chinese":
            instruction = (
                "候选原文本身是否包含回答原问题所需的依据或必要的中间线索？"
                "规定禁止、不允许、不可以，同样是回答依据。判断候选是否相关，不是判断原问题的答案是否为是。"
                "已有证据只能用于理解关系，不算候选自己的内容。"
            )
        question = (f"{instruction}\nCandidate ID: {example['id']}\n"
                    f"Candidate title: {record['title']}\nCandidate passage: {record['text']}")
    options = ("relevant", "irrelevant") if variant == "labels" else ("yes", "no")
    return state, question, options


def call(judge, example, variant, retained=()):
    """Retain token usage and true option logits so latency and readout can be audited."""
    state, question, options = make_prompt(example, variant, retained)
    prompt = f"{HEADER}[State]\n{state}\n\n[Question]\n{question}\n\n[Options]\nA. {options[0]}\nB. {options[1]}\n\nAnswer:"
    started = perf_counter()
    response = judge._post(prompt, judge.config.timeout_seconds)
    score, logits = option_probability(response)
    return {
        "case": example["case"], "id": example["id"], "variant": variant,
        "expected_relevant": example["expected_relevant"], "score": score, "logits": logits,
        "elapsed_ms": (perf_counter() - started) * 1000, "usage": response.get("usage"),
        "state": state, "question": question, "options": list(options),
        "top_logprobs": response["choices"][0]["logprobs"]["content"][0]["top_logprobs"],
    }


def probes():
    """Measure format, option labels and answer-polarity wording on the same passages."""
    report = original_report()
    records, judge = corpus(report), JevEvidenceJudge()
    examples = probe_examples(report, records)
    rows, summaries = [], {}
    for variant in ("current", "plain", "labels", "negative_aware", "chinese",
                    "passage_state", "passage_state_labels"):
        batch = [call(judge, example, variant) for example in examples]
        rows.extend(batch)
        pairs = [(positive["score"], negative["score"]) for positive in batch for negative in batch
                 if positive["case"] == negative["case"] and positive["expected_relevant"]
                 and not negative["expected_relevant"]]
        summaries[variant] = {
            "decisions_correct_at_half": sum((row["score"] > 0.5) == row["expected_relevant"] for row in batch),
            "decisions": len(batch),
            "positive_negative_pairs_correct": sum(p > n for p, n in pairs), "pairs": len(pairs),
            "mean_ms": statistics.mean(row["elapsed_ms"] for row in batch),
        }
        write(OUTPUT / "prompts.json", {"summary": summaries, "rows": rows})
        print(json.dumps({variant: summaries[variant]}, ensure_ascii=False), flush=True)
    write(OUTPUT / "parity-input.json", [row for row in rows if row["variant"] == "current"][:6])


def passage_probes():
    """Append a predeclared text-in-State control without repeating the earlier five controls."""
    report = original_report()
    data = load(OUTPUT / "prompts.json")
    judge = JevEvidenceJudge()
    for variant in ("passage_state", "passage_state_labels"):
        batch = [call(judge, example, variant) for example in probe_examples(report, corpus(report))]
        data["rows"] = [row for row in data["rows"] if row["variant"] != variant] + batch
        pairs = [(p["score"], n["score"]) for p in batch for n in batch
                 if p["case"] == n["case"] and p["expected_relevant"] and not n["expected_relevant"]]
        data["summary"][variant] = {
            "decisions_correct_at_half": sum((row["score"] > 0.5) == row["expected_relevant"] for row in batch),
            "decisions": len(batch), "positive_negative_pairs_correct": sum(p > n for p, n in pairs),
            "pairs": len(pairs), "mean_ms": statistics.mean(row["elapsed_ms"] for row in batch),
        }
        write(OUTPUT / "prompts.json", data)
        print(json.dumps({variant: data["summary"][variant]}, ensure_ascii=False), flush=True)


def english():
    """Use explicit translations of two short development pairs to test language sensitivity."""
    translated = [
        {
            "case": "faq-08-en", "question": "Can I use Hong Kong dollars to buy cross-border high-speed train tickets in mainland China?",
            "id": "RFAQ-05c2931021a95df0", "expected_relevant": True,
            "record": {"title": "Can Hong Kong dollars be used to buy cross-border tickets in mainland China?",
                       "text": "No. Guangzhou-Shenzhen-Hong Kong high-speed rail fares are denominated in RMB. "
                               "Passengers use RMB to buy tickets in mainland China and Hong Kong dollars in Hong Kong."},
        },
        {
            "case": "faq-08-en", "question": "Can I use Hong Kong dollars to buy cross-border high-speed train tickets in mainland China?",
            "id": "RFAQ-5aebb2938d81d0fd", "expected_relevant": False,
            "record": {"title": "Can passengers change seat class on cross-border high-speed trains?",
                       "text": "Yes. When a passenger requests a different seat class on the train, the fare difference "
                               "is charged if the new fare is higher. A lower fare does not lead to a refund."},
        },
        {
            "case": "policy-05-en", "question": "Can the itinerary information notice I downloaded from the website serve as my boarding credential?",
            "id": "POLICY-d10a2dface66d7d49f3e", "expected_relevant": True,
            "record": {"title": "Railway Passenger Transportation Rules / Article 13",
                       "text": "When selling tickets, the railway provides an itinerary information notice containing "
                               "the main ticket information if needed. For tickets bought through the 12306 website, "
                               "passengers may print or download this notice themselves. "
                               "The itinerary information notice cannot serve as a boarding credential."},
        },
        {
            "case": "policy-05-en", "question": "Can the itinerary information notice I downloaded from the website serve as my boarding credential?",
            "id": "RFAQ-944c9e43ddb92436", "expected_relevant": False,
            "record": {"title": "How soon must I pay after reserving a seat on the 12306 website?",
                       "text": "After successfully requesting a seat through the website or mobile app, pay online "
                               "within the displayed payment deadline. Otherwise the seat is released for other passengers."},
        },
    ]
    judge = JevEvidenceJudge()
    rows = [call(judge, example, variant) for variant in ("current", "passage_state") for example in translated]
    write(OUTPUT / "english.json", rows)
    print(json.dumps([{key: row[key] for key in ("case", "id", "variant", "score", "expected_relevant")}
                      for row in rows], ensure_ascii=False, indent=2))


def native(input_path):
    """Compare the publisher's direct MLX readout with the recorded oMLX calls."""
    spec = importlib.util.spec_from_file_location("published_jev_mlx", MODEL / "jev_style_mlx.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    started = perf_counter()
    engine = module.JevStyle(str(MODEL))
    load_ms = (perf_counter() - started) * 1000
    rows = []
    for row in load(input_path):
        started = perf_counter()
        distribution = dict(engine.decide(row["state"], row["question"], row["options"]))
        value = distribution[row["options"][0]]
        rows.append({
            "case": row["case"], "id": row["id"], "omlx_score": row["score"], "native_score": value,
            "absolute_difference": abs(row["score"] - value), "native_ms": (perf_counter() - started) * 1000,
        })
    result = {"load_ms": load_ms, "rows": rows,
              "max_absolute_difference": max(row["absolute_difference"] for row in rows),
              "native_peak_bytes": module.mx.get_peak_memory()}
    name = "native-long.json" if "long" in input_path.stem else "native.json"
    write(OUTPUT / name, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def contexts():
    """Separate contextual contamination from the initial no-context decision."""
    report = original_report()
    records, judge = corpus(report), JevEvidenceJudge()
    examples = [example for example in probe_examples(report, records)
                if example["case"] in {"multihop-01", "keyword-01"}
                and example["id"] in {"POLICY-1e6155232156a322a1e7", "POLICY-ef6551024c04c609a7da",
                                      "RFAQ-e5a1ce2625aa5106", "RFAQ-e553fea47ac2137c"}]
    by_id = {case["id"]: case for case in report["cases"]}
    rows = []
    for example in examples:
        root = "POLICY-77281f2353f21a1dba01" if example["case"] == "multihop-01" else "RFAQ-6da3507949ebd368"
        previous = by_id[example["case"]]["jev"]["trace"][1]["context_evidence_ids"]
        for name, ids in (("none", []), ("one_clean_parent", [root]), ("recorded_context", previous)):
            retained = [{"id": key, "title": records[key]["title"], "text": records[key]["text"]}
                        for key in ids if key != example["id"]]
            row = call(judge, example, "current", retained)
            row["context_kind"] = name
            rows.append(row)
            print(json.dumps({key: row[key] for key in ("case", "id", "context_kind", "score", "elapsed_ms")},
                             ensure_ascii=False), flush=True)
    write(OUTPUT / "contexts.json", rows)
    # Long-context parity also checks the path not covered by the short initial prompts.
    write(OUTPUT / "parity-long-input.json", [row for row in rows if row["context_kind"] == "recorded_context"])


def sanity():
    """Verify the publisher's plain typed-question format on simple bilingual NLI."""
    judge, rows = JevEvidenceJudge(), []
    for language, state, claims in (
        ("en", "Every blue box has a label. This box is blue.",
         [("This box has a label.", True), ("This box has no label.", False)]),
        ("zh", "每个蓝色箱子都有标签。这个箱子是蓝色的。",
         [("这个箱子有标签。", True), ("这个箱子没有标签。", False)]),
    ):
        for hypothesis, expected in claims:
            question = f"Does the premise entail the hypothesis?\nHypothesis: {hypothesis}"
            prompt = f"{HEADER}[State]\nPremise: {state}\n\n[Question]\n{question}\n\n[Options]\nA. yes\nB. no\n\nAnswer:"
            started = perf_counter()
            response = judge._post(prompt, judge.config.timeout_seconds)
            probability, logits = option_probability(response)
            rows.append({"language": language, "state": state, "question": question, "expected": expected,
                         "probability": probability, "logits": logits,
                         "elapsed_ms": (perf_counter() - started) * 1000, "usage": response.get("usage")})
    write(OUTPUT / "sanity.json", rows)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def speed(cold=False):
    """Rotate short serial/parallel runs over the exact same saved long-context prompts."""
    report = original_report()
    records = corpus(report)
    child = next(case for case in report["cases"] if case["id"] == "keyword-01")
    step = child["jev"]["trace"][1]
    examples = [{
        "case": child["id"], "question": child["question"], "id": hit["id"],
        "record": records[hit["id"]], "expected_relevant": None,
    } for hit in step["judgments"][:8]]

    def one(example):
        # Each worker owns its HTTP opener; all calls still use the same oMLX model.
        retained = [{"id": key, "title": records[key]["title"], "text": records[key]["text"]}
                    for key in step["context_evidence_ids"] if key != example["id"]]
        return call(JevEvidenceJudge(), example, "current", retained)

    runs = []
    for position, workers in enumerate((1, 2, 4, 4, 2, 1), 1):
        group = [{**example, "audit_nonce": f"audit_run_{position:02d}"} for example in examples] if cold else examples
        started = perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(one, group))
        run = {"workers": workers, "wall_ms": (perf_counter() - started) * 1000,
               "requests": len(results), "run_local_prefix": cold, "rows": results}
        runs.append(run)
        print(json.dumps({key: value for key, value in run.items() if key != "rows"}), flush=True)
        write(OUTPUT / ("speed-cold.json" if cold else "speed.json"), runs)


def polarity():
    """Both affirmative and negative hypothetical rules are relevant to the same question."""
    judge, examples = JevEvidenceJudge(), []
    for language, question, title, positive, negative in (
        ("zh", "示例系统允许顾客用港币买票吗？", "示例系统的支付币种",
         "示例规则：顾客可以使用港币买票。", "示例规则：顾客不可以使用港币买票。"),
        ("en", "Does the example system allow customers to buy tickets with Hong Kong dollars?",
         "Payment currency in the example system",
         "Example rule: Customers may use Hong Kong dollars to buy tickets.",
         "Example rule: Customers may not use Hong Kong dollars to buy tickets."),
    ):
        for truth, text in ((True, positive), (False, negative)):
            examples.append({
                "case": f"synthetic-{language}", "question": question,
                "id": f"synthetic-{language}-{truth}", "expected_relevant": True,
                "record": {"title": title, "text": text},
            })
    rows = [call(judge, example, variant) for variant in ("current", "passage_state_labels") for example in examples]
    write(OUTPUT / "polarity.json", {"synthetic_only_not_railway_policy": True, "rows": rows})
    print(json.dumps([{key: row[key] for key in ("case", "id", "variant", "score")} for row in rows], indent=2))


def ordinal():
    """Test the publisher's ordered-choice Score pattern instead of a yes/no relevance question."""
    report = original_report()
    judge, rows = JevEvidenceJudge(), []
    options = ["unrelated or a different operation", "related background only",
               "direct answer evidence or a necessary intermediate fact"]
    for example in probe_examples(report, corpus(report)):
        record = example["record"]
        state = f"Candidate title: {record['title']}\nCandidate passage:\n{record['text']}"
        question = (
            "What is this candidate's relevance to the original question? "
            "A rule answering no or stating a restriction counts as answer evidence.\n"
            f"Original question: {example['question']}"
        )
        labels = "\n".join(f"{letter}. {text}" for letter, text in zip("ABC", options))
        prompt = f"{HEADER}[State]\n{state}\n\n[Question]\n{question}\n\n[Options]\n{labels}\n\nAnswer:"
        response = judge._post(prompt, judge.config.timeout_seconds)
        values = {}
        for item in response["choices"][0]["logprobs"]["content"][0]["top_logprobs"]:
            letter = item["token"].strip()
            if letter in "ABC" and len(letter) == 1:
                values[letter] = max(values.get(letter, -math.inf), item["logprob"])
        if set(values) != set("ABC"):
            raise ValueError("Ordinal probe requires real logprobs for all three choices")
        largest = max(values.values())
        weights = [math.exp(values[letter] - largest) for letter in "ABC"]
        distribution = [value / sum(weights) for value in weights]
        score = 0.5 * distribution[1] + distribution[2]
        rows.append({"case": example["case"], "id": example["id"], "expected_relevant": example["expected_relevant"],
                     "score": score, "probabilities": dict(zip(options, distribution)), "usage": response.get("usage")})
    pairs = [(p["score"], n["score"]) for p in rows for n in rows
             if p["case"] == n["case"] and p["expected_relevant"] and not n["expected_relevant"]]
    result = {"summary": {"positive_negative_pairs_correct": sum(p > n for p, n in pairs), "pairs": len(pairs)},
              "rows": rows}
    write(OUTPUT / "ordinal.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def summary():
    """Publish measured findings with the limits of each controlled experiment."""
    fixed = load(OUTPUT / "offline.json")
    prompts = load(OUTPUT / "prompts.json")
    short, long = load(OUTPUT / "native.json"), load(OUTPUT / "native-long.json")
    cold = load(OUTPUT / "speed-cold.json")
    source = original_report()
    records = corpus(source)
    groups = evidence_targets(source["cases"], records)
    missed = [case for case in source["cases"] if case["jev"]["evidence_complete"] is False]
    recovered_in_pool = sum(
        any(group <= {hit["id"] for step in case["jev"]["trace"] for hit in step["judgments"]}
            for group in groups[case["id"]]) for case in missed
    )
    speed_rows = []
    for workers in (1, 2, 4):
        runs = [run for run in cold if run["workers"] == workers]
        speed_rows.append({
            "workers": workers, "mean_ms": statistics.mean(run["wall_ms"] for run in runs),
            "prompt_tokens": sum(row["usage"]["prompt_tokens"] for run in runs for row in run["rows"]),
            "cached_tokens": sum(row["usage"].get("prompt_tokens_details", {}).get("cached_tokens", 0)
                                 for run in runs for row in run["rows"]),
        })
    result = {
        "date": "2026-12-12", "model": "Jev-Style-Qwen3.5-2B-Decision-MLX-bf16",
        "production_search_changed": False, "failed_cases": len(missed),
        "failed_cases_with_all_required_evidence_scored": recovered_in_pool,
        "api_native_max_absolute_difference": max(short["max_absolute_difference"], long["max_absolute_difference"]),
        "prompt_controls": prompts["summary"], "ordinal_control": load(OUTPUT / "ordinal.json")["summary"],
        "cold_prefix_speed": speed_rows, "fixed_score_replays": fixed["complete_at_5"],
        "scoring_fraction": fixed["scoring_fraction"], "requests": fixed["requests"],
        "repeated_candidate_requests": fixed["repeated_candidate_requests"],
        "limits": [
            "Prompt experiments use 13 deliberately selected development passages and 8 relevant/irrelevant pairs.",
            "Recorded-score replays do not rerun models with changed retrieval contexts.",
            "The TypeSafe JEV used by the paper was not called; no equivalent-model benchmark is claimed.",
            "Concurrency measurements use eight local prompts, not a complete production-load benchmark.",
        ],
    }
    write(OUTPUT / "summary.json", result)
    lines = [
        "# JEV 与 SAG2 检索退化诊断", "", "日期：2026-12-12。", "",
        "本次完成独立诊断，生产检索代码及默认评分器保持原状。以下重放结果不是已经修复后的端到端成绩。",
        "", "## 结论", "",
        "退化同时涉及本地 v1 模型的任务适配、二分类评分语义，以及本项目对 SAG2 的候选保留和筛选改动。"
        "模型服务的协议和读出没有发现足以解释这些反例排序的错误。",
        f"8 道回归失分题中，有 {recovered_in_pool} 道的全部标注依据都曾被召回并评分，随后被筛掉或移出候选池。",
        "", "## 模型与接入", "",
        "已下载模型的说明将它标为独立维护的 Jev-Style v1，训练任务主要为五类英文分类与阅读任务。"
        "它不是原版 SAG2 使用的 TypeSafe Jev 1.13，不能直接套用论文模型的指标或相关性校准。",
        f"来源：[本机模型说明]({MODEL / 'README.md'})、"
        "[固定版本 SAG2 说明](../../../references/upstream/sag-benchmark/sag2/README.md)。",
        f"发布者原生 MLX 与 oMLX 使用相同输入比较了 6 条短输入和 4 条长上下文输入，"
        f"最大分差为 {result['api_native_max_absolute_difference']:.5f}；代表性的错误排序在两边均出现。",
        "简单的中英文自然语言推断四例均判断正确。测试说明基本模型和选项读出正常，"
        "不能证明它对铁路证据相关性、否定规定和多跳必要性也可靠。",
        "", "## 提示与评分", "",
        "选择 5 个开发问题的 13 条明确正负候选，构成 8 对必要证据与无关证据。"
        "它们是有意选择的诊断样例，以下结果不代表通用准确率。",
        "", "| 提示变体 | 0.5 门槛判断正确 | 正证据排在负证据前 |",
        "| --- | ---: | ---: |",
    ]
    for variant, values in prompts["summary"].items():
        lines.append(f"| {variant} | {values['decisions_correct_at_half']}/13 "
                     f"| {values['positive_negative_pairs_correct']}/8 |")
    lines.extend([
        "", f"三档有序 Score 控制组为 {result['ordinal_control']['positive_negative_pairs_correct']}/8 对排序正确。"
        "改用相关性标签、中文、自然文本、正文放入 State 或强调否定答案均未完全恢复排序。"
        "两个反例译成英文后也仍然排错，因此不能只归因于中文。",
        "虚构规则的极性对照中，肯定和否定答案都与问题同等相关。当前格式却给中文肯定规则约 0.928、"
        "否定规则约 0.453；英文约 0.950 与 0.165。"
        "这是把问题答案的肯定程度混入证据相关性的行为证据，不是对模型内部机制的证明。",
        "", "## 实现差异", "",
        "| 本项目当前实现 | 固定版本 SAG2 或应有业务处理 | 影响 |",
        "| --- | --- | --- |",
        "| 分数大于 0.5 才保留 | SAG2 连续排序，没有此硬门槛 | 未验证的校准变成不可逆淘汰 |",
        "| 历史分与本轮分取最大值 | 原版用本轮分重新排序 | 首轮误判不能纠正，审计中有 54 条此类低本轮分记录 |",
        "| 只携带模型当前前五条 | 原版保护 BM25 初查前五并携带历轮种子 | 初查正确候选过早消失；40 个模型查询中丢失了 104 个初查前五候选席位 |",
        "| 选完五条后才过滤联程场景 | 应在最终数量截断前应用场景限制 | 先让错误场景占位，过滤后不回填 |",
        "| 中文连续截取四到六字 | 原版使用分词、词频、问题上下文及种子权重 | 出现“效身份证件购”等不完整片段 |",
        "| Jaccard 硬去重 | 原版对前十条做 DPP 多样性排序 | 多样性处理不等价；尚未单独量化其净影响 |",
        "", "源码定位：", "",
        "- [当前检索循环](../../../scripts/kb_sag2.py:109)",
        "- [当前业务过滤](../../../scripts/kb_customer_search.py:420)",
        "- [当前提词](../../../scripts/kb_keywords.py:59)",
        "- [固定版本 SAG2](../../../references/upstream/sag-benchmark/sag2/scripts/sag2.py:983)",
        "", "## 固定旧分数的重放", "",
        "| 选择方式 | 标注证据完整题数 |",
        "| --- | ---: |",
        f"| 当前实现 | {fixed['complete_at_5']['current']}/51 |",
        f"| 只取消最终 0.5 门槛 | {fixed['complete_at_5']['no_threshold']}/51 |",
        f"| 只采用最后一轮分数 | {fixed['complete_at_5']['latest']}/51 |",
        f"| 保留全部已评分记录、取消门槛、场景过滤早于截断 | "
        f"{fixed['complete_at_5']['union_no_threshold_filter_before']}/51 |",
        "", "最后一项联合改变三个最终选择条件，保留既有最大分策略，且复用了旧上下文下的分数。"
        "它证明实现会影响结果，不能解读为单一修改就能恢复五题，也不能取代重新运行完整检索的验证。",
        "", "## 耗时", "",
        f"40 个实际模型查询共 {fixed['requests']} 次串行判断，其中 {fixed['repeated_candidate_requests']} 次评价已经出现的候选。"
        f"评分调用序列占查询时间 {100 * fixed['scoring_fraction']:.2f}%。",
        "儿童占座题初轮按标注已覆盖必要来源，初轮 20 次评分花 5.17 秒；后两轮再用 31 次评分、11.50 秒。"
        "这只是事后对照：运行时必须依据任务完成条件停止，不能读取评测答案判断完整性。",
        "最初的重复输入并发测试受到完整提示缓存污染。加入每组独立前缀、记录真实缓存 token 后，结果如下：",
        "", "| 并发 | 同样八条长输入平均耗时 | 输入 / 缓存 token |",
        "| --- | ---: | ---: |",
    ])
    for row in speed_rows:
        lines.append(f"| {row['workers']} | {row['mean_ms'] / 1000:.3f} 秒 "
                     f"| {row['prompt_tokens']} / {row['cached_tokens']} |")
    lines.extend([
        "", "组间加入独立前缀，组内仍可复用部分共享输入，实际缓存量已列在表中。"
        "本机这组测试未显示稳定的并发提速。优化应优先减少候选数量、重复预填充和无收益轮次，"
        "再验证共享上下文批量评分；不能把缓存命中的成绩当作四并发加速。",
        "", "## 修正顺序", "",
        "1. 对齐候选保护、软排序、本轮重评和多样性处理，先应用业务范围约束，再截断结果；用无模型控制组检查丢证据问题。",
        "2. 将“证据相关性”与“原问题答案为是”分开定义，固定候选与上下文测试评分器；提示和评分类型须通过正负证据排序验证。",
        "3. 用可验证的任务完成条件控制补查，对未登记任务保留证据不足状态；减少逐条串行调用并测量真正的预填充及缓存成本。",
        "4. 修正后重跑完整回归与独立业务审核题，再判断当前 v1 是否适合作为评分器。当前原算法继续默认。",
        "", "全部分数、完整提示、真实选项 logprobs、token 用量和运行时间保存在本目录 JSON 文件。"
        "可运行 `python3 knowledge-base/scripts/audit_jev_retrieval.py --help` 查看复查入口。", "",
    ])
    (OUTPUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"report": str(OUTPUT / "report.md"), "summary": str(OUTPUT / "summary.json")}, ensure_ascii=False))


def main():
    """Run only the diagnostic requested on the command line."""
    global OUTPUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["offline", "probes", "passage-probes", "english",
                                       "native", "contexts", "sanity", "speed", "speed-cold", "polarity", "ordinal", "summary"])
    parser.add_argument("--input", type=Path, default=OUTPUT / "parity-input.json")
    parser.add_argument("--output", type=Path, required=True,
                        help="A separate output directory; the original diagnosis is immutable")
    args = parser.parse_args()
    OUTPUT = args.output.resolve()
    if not OUTPUT.is_relative_to(ROOT) or OUTPUT == (ROOT / "runtime/reports/jev-audit").resolve():
        raise ValueError("Use a new output directory inside the knowledge workspace")
    if args.mode == "offline":
        offline()
    elif args.mode == "probes":
        probes()
    elif args.mode == "passage-probes":
        passage_probes()
    elif args.mode == "english":
        english()
    elif args.mode == "contexts":
        contexts()
    elif args.mode == "sanity":
        sanity()
    elif args.mode == "speed":
        speed()
    elif args.mode == "speed-cold":
        speed(cold=True)
    elif args.mode == "polarity":
        polarity()
    elif args.mode == "ordinal":
        ordinal()
    elif args.mode == "summary":
        summary()
    else:
        native(args.input)


if __name__ == "__main__":
    main()
