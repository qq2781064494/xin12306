"""Collect and parse large, versioned railway sources without executing JavaScript."""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

from collect_official_faq import fetch
from prepare_data import clean_text, digest, json_bytes

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "datasets/railway-large-v1"
CUSTOMER_OUTPUT = ROOT / "datasets/railway-customer-service-v1"
AS_OF = "2026-12-11"
SEEDS = [
    ("stations", "https://kyfw.12306.cn/otn/resources/js/framework/station_name.js", "raw/stations.js"),
    ("trains", "https://kyfw.12306.cn/otn/resources/js/query/train_list.js", "raw/trains.js"),
    ("current-rules-page", "https://mobile.12306.cn/otsmobile/h5/otsbussiness/info/transportationRules.html", "raw/current-rules.html"),
    ("law-index", "https://www.12306.cn/mormhweb/kygfwj/flgz/", "raw/law-index.html"),
    ("policy-index", "https://www.12306.cn/mormhweb/kygfwj/gfxwj/", "raw/policy-index.html"),
]
CN_NUMBER = "〇零一二三四五六七八九十百千万两"


def read_json(path: Path):
    """Use structured parsers for remote data and manifests."""
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value):
    """Only generated manifests are written here."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes(value))


def identifier(prefix: str, value: str) -> str:
    """Stable IDs remain independent of file ordering."""
    return prefix + "-" + digest(value.encode("utf-8"))[:20]


class LinkParser(HTMLParser):
    """Extract ordinary source links and script paths as data."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.scripts = [], []
        self.href, self.label = None, []

    def handle_starttag(self, tag, attrs):
        """Never execute a downloaded script while discovering content."""
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.href, self.label = attrs["href"], []
        elif tag == "script" and attrs.get("src"):
            self.scripts.append(attrs["src"])

    def handle_data(self, value):
        """Collect the visible title attached to each link."""
        if self.href:
            self.label.append(value)

    def handle_endtag(self, tag):
        """Keep title and destination together for provenance."""
        if tag == "a" and self.href:
            self.links.append((self.href, clean_text("".join(self.label))))
            self.href, self.label = None, []


class VisibleHTML(HTMLParser):
    """Extract paragraph boundaries and discard scripts, styles and comments."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.buffer = 0, []

    def handle_starttag(self, tag, attrs):
        """Retain cell and paragraph boundaries so numbers do not concatenate."""
        if tag in {"script", "style", "noscript"}:
            self.skip += 1
        elif tag in {"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4"}:
            self.buffer.append("\n")

    def handle_endtag(self, tag):
        """Closing a block also terminates its visible paragraph."""
        if tag in {"script", "style", "noscript"}:
            self.skip = max(0, self.skip - 1)
        elif tag in {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4"}:
            self.buffer.append("\n")

    def handle_data(self, value):
        """Source scripts are excluded rather than evaluated."""
        if not self.skip:
            self.buffer.append(value)

    def text(self):
        """Normalize layout whitespace, preserving clauses and negation."""
        return clean_text("".join(self.buffer))


def parse_stations(content: str) -> list[dict]:
    """Parse the official station string as a literal, never as executable JS."""
    match = re.fullmatch(r"\s*var\s+station_names\s*=\s*(.+?)\s*;?\s*", content, re.S)
    if not match:
        raise ValueError("Unrecognized official station assignment")
    value = ast.literal_eval(match[1].rstrip(";"))
    if not isinstance(value, str):
        raise ValueError("Station data is not a string")
    stations = {}
    for position, row in enumerate(value.split("@")):
        if not row:
            continue
        fields = row.split("|")
        if len(fields) < 6 or not re.fullmatch(r"[A-Z]{3}", fields[2]):
            raise ValueError(f"Invalid station record at {position}")
        record = {
            "id": "STATION-" + fields[2], "name": fields[1], "telecode": fields[2],
            "pinyin": fields[3], "abbreviation": fields[4], "index_key": fields[0],
            "source_city_label": fields[7] if len(fields) > 7 else None,
            "raw_fields": fields, "raw_position": position,
        }
        if record["id"] in stations and stations[record["id"]]["name"] != record["name"]:
            raise ValueError("One telecode is assigned to different station names")
        stations[record["id"]] = record
    if len(stations) < 2000:
        raise ValueError("Official station table is unexpectedly small")
    return sorted(stations.values(), key=lambda item: item["id"])


def parse_trains(content: str) -> tuple[list[dict], list[dict], dict]:
    """Separate dated service rows from distinct train/endpoint signatures."""
    payload = re.sub(r"^\s*var\s+train_list\s*=\s*", "", content, count=1).strip().rstrip(";")
    values = json.loads(payload)
    routes, dated = {}, {}
    raw_count = 0
    for service_date, categories in sorted(values.items()):
        date.fromisoformat(service_date)
        for category, items in categories.items():
            for ordinal, item in enumerate(items):
                raw_count += 1
                label = item["station_train_code"]
                match = re.fullmatch(r"(.+?)\((.+?)-(.+?)\)", label)
                if not match:
                    raise ValueError(f"Unknown train endpoints format: {label}")
                code, start, end = match.groups()
                key = json.dumps([code, item["train_no"], start, end], ensure_ascii=False)
                route_id = identifier("TRAIN", key)
                if route_id not in routes:
                    routes[route_id] = {
                        "id": route_id, "display_code": code, "internal_train_no": item["train_no"],
                        "start_station": start, "end_station": end, "source_category": category,
                        "observed_service_dates": [],
                    }
                routes[route_id]["observed_service_dates"].append(service_date)
                dated_id = identifier("SERVICE", service_date + key)
                dated[dated_id] = {
                    "id": dated_id, "train_id": route_id, "service_date": service_date,
                    "source_category": category, "source_array_position": ordinal,
                }
    for route in routes.values():
        route["observed_service_dates"] = sorted(set(route["observed_service_dates"]))
        route["date_start"] = route["observed_service_dates"][0]
        route["date_end"] = route["observed_service_dates"][-1]
        route["temporal_status"] = "historical_snapshot" if route["date_end"] < AS_OF else "dated_snapshot"
    summary = {
        "date_start": min(values), "date_end": max(values), "service_dates": len(values),
        "raw_service_rows": raw_count, "unique_service_rows": len(dated),
        "distinct_train_endpoint_records": len(routes),
    }
    return sorted(routes.values(), key=lambda item: item["id"]), sorted(dated.values(), key=lambda item: item["id"]), summary


def rendered_js_text(content: str) -> str:
    """Decode only Vue text-node literals; do not run webpack or browser code."""
    values = []
    for match in re.finditer(r"(?:\w+)\._v\(\s*(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')\s*\)", content, re.S):
        literal = match[1]
        try:
            value = json.loads(literal) if literal.startswith('"') else ast.literal_eval(literal)
        except (ValueError, SyntaxError):
            continue
        if isinstance(value, str) and value.strip():
            values.append(value)
    text = clean_text("\n".join(values))
    if "第一条" not in text or "2026年6月1日起施行" not in text:
        raise ValueError("Current transportation rules did not contain expected source clauses")
    return text


def article_chunks(text: str, title: str) -> list[dict]:
    """Keep complete numbered articles so exceptions are not split away."""
    matches = list(re.finditer(rf"^第[{CN_NUMBER}0-9]+条(?:之[{CN_NUMBER}]+)?(?=[\s\u4e00-\u9fff])", text, re.M))
    if matches:
        result = []
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            passage = text[match.start():end].strip()
            result.append({"title": title + " / " + match.group().strip(),
                           "text": passage, "char_start": match.start(),
                           "char_end": match.start() + len(passage)})
        return result
    # Notices without article numbering use bounded, complete paragraph groups.
    paragraphs, current, start = text.splitlines(), [], 0
    result = []
    for paragraph in paragraphs:
        if sum(map(len, current)) > 800:
            passage = "\n".join(current)
            result.append({"title": title, "text": passage, "char_start": start,
                           "char_end": start + len(passage)})
            start += len(passage) + 1
            current = []
        if paragraph.strip():
            current.append(paragraph)
    if current:
        passage = "\n".join(current)
        result.append({"title": title, "text": passage, "char_start": start, "char_end": len(text)})
    return result


class ArticleBody(VisibleHTML):
    """Handle quoted and unquoted legacy attributes with the HTML parser."""

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.found = False

    def handle_starttag(self, tag, attrs):
        """Stop at the article container, excluding footer and related links."""
        attrs = dict(attrs)
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif not self.found and (
                "TRS_Editor" in attrs.get("class", "").split()
                or "content_text" in attrs.get("class", "").split()
                or attrs.get("id", "").startswith("TRS_AUTOADD_")
                or attrs.get("id") in {"newContent", "content"}
            ):
                self.depth, self.found = 1, True
        if self.depth:
            super().handle_starttag(tag, attrs.items())

    def handle_endtag(self, tag):
        """Maintain only div nesting; obsolete font tags can be malformed."""
        if self.depth:
            super().handle_endtag(tag)
            if tag == "div":
                self.depth -= 1

    def handle_data(self, value):
        """Only actual article text becomes evidence."""
        if self.depth:
            super().handle_data(value)


def archive_text(content: str) -> str:
    """Extract the document body instead of adding site navigation to knowledge."""
    parser = ArticleBody()
    parser.feed(content)
    if not parser.found:
        raise ValueError("Cannot identify archive article body")
    return parser.text()


def collect(directory: Path, refresh=False, include_history=False) -> dict:
    """Use only public 12306 URLs; source dates and archive status remain explicit."""
    directory.mkdir(parents=True, exist_ok=True)
    sources, failures = [], []

    def obtain(source_id, url, relative, title, role):
        host = urlparse(url).hostname or ""
        if host != "12306.cn" and not host.endswith(".12306.cn"):
            raise ValueError("Unexpected source hostname")
        result = fetch(url, directory / relative, refresh=refresh)
        source = {
            "id": source_id, "url": url, "snapshot": relative, "title": title,
            "role": role, "retrieved_at": AS_OF, **result,
        }
        if result["download_status"] == "failed":
            failures.append(source)
        else:
            sources.append(source)
        print(f"{source_id}: {result['download_status']}", flush=True)
        return source

    selected_seeds = SEEDS if include_history else [SEEDS[0], SEEDS[2]]
    for source_id, url, path in selected_seeds:
        obtain(source_id, url, path, source_id, "data" if source_id in {"stations", "trains"} else "index")
    page = directory / "raw/current-rules.html"
    if page.exists():
        parser = LinkParser()
        parser.feed(page.read_text(encoding="utf-8-sig"))
        for path in parser.scripts:
            if "/transportationRules." in path:
                obtain("current-rules", urljoin(SEEDS[2][1], path), "raw/current-rules.js",
                       "中国国家铁路集团有限公司铁路旅客运输规程（2026年6月1日起施行）", "current_policy_text")
    seen = set()
    for source_id, url, relative in SEEDS[3:]:
        if not include_history:
            break
        path = directory / relative
        if not path.exists():
            continue
        parser = LinkParser()
        parser.feed(path.read_text(encoding="utf-8-sig"))
        for href, title in parser.links:
            target = urljoin(url, href)
            if not re.search(r"/kygfwj/(?:flgz|gfxwj)/\d{6}/.*\.html$", target):
                continue
            if target in seen or any(word in title for word in ("合同法", "侵权责任法")):
                continue
            seen.add(target)
            identity = identifier("archive", target)
            obtain(identity, target, "raw/archive/" + identity + ".html", title,
                   "archival_policy_requires_review")
    registry = {"dataset_id": "xin12306-railway-large-v1" if include_history else "xin12306-customer-service-large-v1",
                "profile": "with_optional_history" if include_history else "customer_service_only", "as_of": AS_OF,
                "sources": sources, "failed_sources": failures}
    write_json(directory / "acquisition.json", registry)
    return registry


def main() -> int:
    """Expose acquisition and actual source counts before generating any QA."""
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["download", "inspect"])
    parser.add_argument("--output", type=Path, default=CUSTOMER_OUTPUT)
    parser.add_argument("--include-history", action="store_true")
    args = parser.parse_args()
    directory = args.output.resolve()
    if args.command == "download":
        registry = collect(directory, include_history=args.include_history)
        result = {"downloaded_sources": len(registry["sources"]),
                  "failed_sources": len(registry["failed_sources"])}
    else:
        stations = parse_stations((directory / "raw/stations.js").read_text(encoding="utf-8-sig"))
        train_info = {"included": False}
        if args.include_history:
            _, _, train_info = parse_trains((directory / "raw/trains.js").read_text(encoding="utf-8-sig"))
        text = rendered_js_text((directory / "raw/current-rules.js").read_text(encoding="utf-8-sig"))
        result = {"station_records": len(stations), "train_source": train_info,
                  "current_rules_characters": len(text),
                  "current_rule_articles": len(article_chunks(text, "运输规程"))}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
