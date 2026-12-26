"""Extractive ICM notes and candidate relations, driven by source structure rather than QA cases."""

import math
import re
from collections import Counter

from kb_core import encode
from kb_lexical import lexical_terms

NUMBER = re.compile(r"^\s*(?:(\d+)[．.、]|[（(]([一二三四五六七八九十\d]+)[）)])\s*", re.M)
LIMIT = re.compile(r"仅|如果|应当|必须|不得|不能|除外|之前|以后|以内|未满|至少|不超过|条件")
ARTICLE = re.compile(r"第[一二三四五六七八九十百零〇\d]+条")


def pieces(text):
    """Only split a genuine multi-item list. Its lead-in travels with every extracted item."""
    marks = list(NUMBER.finditer(text))
    if len(marks) < 2:
        return [(text.strip(), "", 0, len(text))]
    arabic = [mark[1] for mark in marks]
    if all(arabic) and [int(n) for n in arabic] != list(range(int(arabic[0]), int(arabic[0]) + len(marks))):
        return [(text.strip(), "", 0, len(text))]
    lead = text[:marks[0].start()].strip()
    return [(text[m.start():marks[i+1].start() if i+1 < len(marks) else len(text)].strip(),
             lead, m.start(), marks[i+1].start() if i+1 < len(marks) else len(text))
            for i, m in enumerate(marks)]


def generate_notes(notes, blocks):
    """Preserve source wording in summaries and keep unconfirmed lexical links as suggestions."""
    counts = {key: Counter(lexical_terms(block["title"] + "\n" + block["text"])) for key, block in blocks.items()}
    df = Counter(term for values in counts.values() for term in values)
    concepts = {}
    for block_id, block in blocks.items():
        terms = sorted(counts[block_id], key=lambda t: -(counts[block_id][t] * math.log(1 + len(blocks)/df[t])))
        terms = [t for t in terms if len(t) > 1 and not t.isdigit()][:12]
        parts = pieces(block["text"])
        for i, (quote, lead, start, end) in enumerate(parts, 1):
            key = block_id if len(parts) == 1 else f"{block_id}-{i}"
            title = block["title"] + (f" · 第{i}项" if len(parts) > 1 else "")
            evidence = [{"block": block_id, "quote": quote}]
            if lead:
                evidence.insert(0, {"block": block_id, "quote": lead})
            candidates = []
            for other, values in counts.items():
                shared = sorted(set(terms) & values.keys())
                if other != block_id and len(shared) >= 2:
                    candidates.append({"block": other, "shared_terms": shared, "status": "suggested"})
            meta = {"id": key, "title": title, "aliases": [], "related": [], "evidence": evidence,
                    "keywords": terms, "source_span": {"block": block_id, "start": start, "end": end},
                    "relation_candidates": candidates[:5], "processor": "rules-1"}
            boundary = lead or (quote if LIMIT.search(quote) else "")
            body = (f"# {title}\n\n## 结论\n\n" + (lead + "\n\n" if lead else "") + quote
                    + f"\n\n## 适用边界\n\n{boundary}\n\n## 待核实事项\n\n"
                    "自动摘录。请核对上级条件、例外和候选关系的实际含义。\n")
            (notes / f"{key}.md").write_text("---\n" + encode(meta).decode() + "---\n" + body, encoding="utf-8")
            concepts[key] = meta
    # Explicit article references are resolvable within this version. Textual similarity stays advisory.
    articles = {}
    for key, note in concepts.items():
        found = ARTICLE.search(note["title"])
        if found:
            articles.setdefault(found[0], []).append(key)
    for key, note in concepts.items():
        targets = {target for cite in note["evidence"] for label in ARTICLE.findall(cite["quote"])
                   for target in articles.get(label, []) if target != key
                   and not set(c["block"] for c in concepts[target]["evidence"])
                   & set(c["block"] for c in note["evidence"])}
        if targets:
            note["related"] = sorted(targets)
            path = notes / f"{key}.md"
            _, body = path.read_text(encoding="utf-8")[4:].split("\n---\n", 1)
            path.write_text("---\n" + encode(note).decode() + "---\n" + body, encoding="utf-8")
    return concepts
