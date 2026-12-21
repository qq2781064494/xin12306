#!/usr/bin/env python3
"""Download the public 12306 FAQ catalogue and build a traceable dataset."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import unicodedata
import zipfile
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from prepare_data import FAQParser, clean_text, digest, json_bytes, jsonl_bytes

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://kyfw.12306.cn/otn/gonggao/"
DATASET_ID = "xin12306-official-faq-v1"
DEFAULT = ROOT / "datasets/12306-faq-v1"


class CatalogueParser(HTMLParser):
    """Discover pages from the site's own navigation instead of guessing URLs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.category = ""
        self.in_dd = False
        self.capture = None
        self.buffer = []
        self.page_id = None
        self.pages = {}

    def handle_starttag(self, tag, attrs):
        """FAQ navigation uses help-prefixed dd IDs and named anchors."""
        attrs = dict(attrs)
        if tag == "dt":
            self.capture, self.buffer = "category", []
        elif tag == "dd":
            self.in_dd = attrs.get("id", "").startswith("help")
        elif tag == "a" and self.in_dd:
            page_id = attrs.get("id", "")
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", page_id):
                self.page_id, self.capture, self.buffer = page_id, "page", []

    def handle_endtag(self, tag):
        """Preserve navigation labels as dataset topic metadata."""
        if tag == "dt" and self.capture == "category":
            self.category = clean_text("".join(self.buffer))
            self.capture = None
        elif tag == "a" and self.capture == "page":
            self.pages[self.page_id] = {
                "page_id": self.page_id,
                "topic": clean_text("".join(self.buffer)),
                "category": self.category,
                "url": BASE + self.page_id + ".html",
                "scope": "cross_border_rail" if "跨境" in self.category else "ordinary_domestic_rail",
            }
            self.capture = None
        elif tag == "dd":
            self.in_dd = False

    def handle_data(self, data):
        """Comments and scripts are not treated as navigation entries."""
        if self.capture:
            self.buffer.append(data)


class DatasetFAQParser(FAQParser):
    """Keep cell boundaries when official answers contain tables."""

    def handle_starttag(self, tag, attrs):
        """Visible table cells must not be concatenated into false numbers."""
        if self.capture and tag in {"td", "th", "tr", "div"}:
            self.buffer.append("\n")
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        """Some one-question official pages omit the numeric question prefix."""
        if tag == "dt" and self.capture == "dt" and self.list_depth:
            text = clean_text("".join(self.buffer))
            if text and not re.match(r"^\d+[.．、]\s*", text):
                self.question = (None, text)
                self.capture, self.buffer = None, []
                return
        super().handle_endtag(tag)


def read(path: Path):
    """Read a local manifest as structured data."""
    return json.loads(path.read_text(encoding="utf-8"))


def normalize(value: str) -> str:
    """Deduplicate layout differences while retaining punctuation and negation."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).lower()


def fetch(url: str, target: Path, refresh=False) -> dict:
    """Cache actual downloads; a failed request never replaces an existing file."""
    if target.exists() and not refresh:
        return {"download_status": "cached", "sha256": digest(target.read_bytes()),
                "bytes": target.stat().st_size}
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".part")
    result = subprocess.run([
        "curl", "-fL", "--silent", "--show-error", "--connect-timeout", "10",
        "--max-time", "25", "--retry", "1", "--retry-delay", "1",
        "-o", str(temporary), url,
    ], capture_output=True, text=True, timeout=65)
    if result.returncode:
        if temporary.exists():
            temporary.unlink()
        return {"download_status": "failed", "error": result.stderr.strip()[-500:]}
    temporary.replace(target)
    return {"download_status": "downloaded", "sha256": digest(target.read_bytes()),
            "bytes": target.stat().st_size}


def download(directory: Path, as_of: str, refresh=False) -> dict:
    """Visit every advertised FAQ page once, keeping a download audit trail."""
    start = directory / "raw/children.html"
    seed = fetch(BASE + "children.html", start, refresh)
    if seed["download_status"] == "failed":
        raise ValueError(f"Could not obtain official navigation: {seed['error']}")
    parser = CatalogueParser()
    parser.feed(start.read_text(encoding="utf-8-sig"))
    if len(parser.pages) < 20:
        raise ValueError("Unexpectedly incomplete official FAQ catalogue")
    sources = []
    for page in sorted(parser.pages.values(), key=lambda item: item["page_id"]):
        path = directory / "raw" / (page["page_id"] + ".html")
        result = fetch(page["url"], path, refresh)
        sources.append({**page, **result, "snapshot": str(path.relative_to(directory)),
                        "retrieved_at": as_of, "published_at": None,
                        "effective_from": None, "effective_to": None})
        print(f"{page['page_id']}: {result['download_status']}", flush=True)
    manifest = {"dataset_id": DATASET_ID, "as_of": as_of,
                "catalogue_url": BASE + "children.html", "sources": sources}
    (directory / "acquisition.json").write_bytes(json_bytes(manifest))
    return manifest


def assemble(directory: Path) -> tuple[dict[str, bytes], dict]:
    """Extract visible source answers, deduplicate exact QA pairs and audit coverage."""
    acquisition = read(directory / "acquisition.json")
    records, sources, failed = {}, [], []
    raw_pair_count = 0
    for source in acquisition["sources"]:
        if source["download_status"] == "failed":
            failed.append({"page_id": source["page_id"], "reason": source["error"]})
            continue
        path = (directory / source["snapshot"]).resolve()
        if not path.is_relative_to(directory.resolve()):
            raise ValueError("Snapshot path leaves the dataset directory")
        content = path.read_bytes()
        if digest(content) != source["sha256"]:
            raise ValueError(f"Snapshot checksum mismatch: {source['page_id']}")
        parser = DatasetFAQParser()
        parser.feed(content.decode("utf-8-sig"))
        if not parser.records:
            failed.append({"page_id": source["page_id"], "reason": "no_numbered_visible_faq"})
        sources.append({**source, "faq_count": len(parser.records)})
        for number, question, answer, line in parser.records:
            raw_pair_count += 1
            identity = digest((
                source["scope"] + "\n" + normalize(question) + "\n" + normalize(answer)
            ).encode("utf-8"))
            reference = {
                "page_id": source["page_id"], "url": source["url"], "topic": source["topic"],
                "category": source["category"], "snapshot": source["snapshot"],
                "source_sha256": source["sha256"], "question_number": number,
                "answer_html_line": line,
            }
            if identity in records:
                records[identity]["sources"].append(reference)
                continue
            records[identity] = {
                "id": "RFAQ-" + identity[:16], "dataset_id": DATASET_ID,
                "question": question, "answer": answer,
                "answer_sha256": digest(answer.encode("utf-8")),
                "scope": source["scope"], "topic": source["topic"], "category": source["category"],
                "origin": "official_web_extracted", "sources": [reference],
                "retrieved_at": acquisition["as_of"], "effective_from": None, "effective_to": None,
                "review_status": "source_extracted_policy_unreviewed",
                "content_group": "Q-" + digest((source["scope"] + normalize(question)).encode("utf-8"))[:16],
            }
    faqs = sorted(records.values(), key=lambda item: (item["category"], item["topic"], item["id"]))
    if len(faqs) < 100:
        raise ValueError(f"Only {len(faqs)} unique FAQ pairs; dataset is still too incomplete")
    question_counts = Counter(item["content_group"] for item in faqs)
    for item in faqs:
        item["potential_answer_variants"] = question_counts[item["content_group"]] > 1
    artifacts = {
        "faq.jsonl": jsonl_bytes(faqs),
        "sources.json": json_bytes(sources),
    }
    # A readable view is regenerated from the canonical JSONL, never edited separately.
    preview = ["# 12306 官方 FAQ 数据集", "", "答案为网页原文抽取，未由模型生成；政策业务审核尚未完成。", ""]
    for item in faqs:
        source = item["sources"][0]
        preview.extend([
            f"## {item['id']} {item['question']}", "",
            f"分类：{item['category']} / {item['topic']}；范围：{item['scope']}。", "",
            item["answer"], "", f"来源：{source['url']}", "",
        ])
    artifacts["faq.md"] = ("\n".join(preview) + "\n").encode("utf-8")
    summary = {
        "dataset_id": DATASET_ID, "version": "1.0", "as_of": acquisition["as_of"],
        "faq_count": len(faqs), "raw_qa_pair_count": raw_pair_count,
        "exact_duplicates_merged": raw_pair_count - len(faqs),
        "advertised_pages": len(acquisition["sources"]),
        "downloaded_pages": len(sources),
        "faq_pages": sum(source["faq_count"] > 0 for source in sources),
        "failed_or_unparsed_pages": failed,
        "category_counts": dict(sorted(Counter(item["category"] for item in faqs).items())),
        "scope_counts": dict(sorted(Counter(item["scope"] for item in faqs).items())),
        "potential_answer_variant_records": sum(item["potential_answer_variants"] for item in faqs),
        "generated_answer_count": 0,
        "original_railbench": False, "original_64700_pair_faq": False,
        "review_status": "source_extracted_policy_unreviewed",
        "checks": {
            "raw_snapshot_hashes": "pass", "source_locations": "pass",
            "unique_ids": "pass", "exact_qa_deduplication": "pass",
            "domestic_cross_border_separation": "pass",
        },
        "artifact_sha256": {name: digest(content) for name, content in artifacts.items()},
        "limitations": [
            "Publication and effective dates are unknown; retrieval date is not an effective date.",
            "Public access does not establish an open redistribution licence.",
            "This is an independently collected corpus, not the RailBench benchmark.",
            "No live inventory, price, order or personal records are included.",
        ],
    }
    artifacts["manifest.json"] = json_bytes(summary)
    return artifacts, summary


def build(directory: Path, check=False) -> dict:
    """Rebuild offline or verify every generated byte against raw snapshots."""
    artifacts, summary = assemble(directory)
    for name, content in artifacts.items():
        path = directory / name
        if check:
            if not path.exists() or path.read_bytes() != content:
                raise ValueError(f"Generated artifact missing or changed: {name}")
        else:
            path.write_bytes(content)
    return summary


def package(directory: Path) -> Path:
    """Create a portable archive with raw sources, normalized data and provenance."""
    build(directory, check=True)
    target = directory.parent / (directory.name + ".zip")
    members = [
        directory / name for name in
        ["README.md", "acquisition.json", "sources.json", "manifest.json", "faq.jsonl", "faq.md"]
        if (directory / name).exists()
    ]
    members.extend(
        directory / source["snapshot"] for source in read(directory / "acquisition.json")["sources"]
        if source["download_status"] != "failed"
    )
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(members):
            archive.write(path, str(Path(directory.name) / path.relative_to(directory)))
    target.with_suffix(".zip.sha256").write_text(
        digest(target.read_bytes()) + "  " + target.name + "\n", encoding="ascii"
    )
    return target


def main() -> int:
    """Keep data acquisition independent of the retrieval implementation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["download", "build", "check", "package"])
    parser.add_argument("--output", type=Path, default=DEFAULT)
    parser.add_argument("--as-of", default="2026-12-11")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    directory = args.output.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        if args.command == "download":
            result = download(directory, args.as_of, args.refresh)
            print(json.dumps({"advertised_pages": len(result["sources"])}, ensure_ascii=False))
        elif args.command == "package":
            print(package(directory))
        else:
            result = build(directory, check=args.command == "check")
            print(json.dumps({
                "check": "pass", "faq_count": result["faq_count"],
                "faq_pages": result["faq_pages"], "category_counts": result["category_counts"],
                "failed_or_unparsed_pages": result["failed_or_unparsed_pages"],
            }, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"fail: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
