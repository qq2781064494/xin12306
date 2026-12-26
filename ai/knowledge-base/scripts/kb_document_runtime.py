"""Versioned document search data: publish-time statistics and a bounded, thread-safe release cache."""

import json
import math
import os
import sqlite3
import sys
import tempfile
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from kb_core import encode, load, sha
from kb_documents import file_digest
from kb_lexical import lexical_terms
from kb_keywords import literal

# Bump when tokenization or the statistics format changes; never reuse incompatible derived data.
STATISTICS_VERSION = "document-lexical-1"


def compile_statistics(records):
    """Compute each source's word counts once and scope-specific IDF using the original formula."""
    counts = {key: dict(Counter(lexical_terms(row.get('article', row['title']) + '\n' + row['text'])))
              for key, row in sorted(records.items())}
    groups = {None: list(sorted(records))}
    for key, row in sorted(records.items()):
        groups.setdefault(row['source']['category'], []).append(key)
    scopes = []
    for category, ids in groups.items():
        postings = defaultdict(list)
        for key in ids:
            for term in counts[key]:
                postings[term].append(key)
        total = len(ids)
        scopes.append({'category': category, 'ids': ids, 'postings': dict(postings),
            'idf': {term: math.log(1 + (total-len(keys)+.5)/(len(keys)+.5))
                    for term, keys in postings.items()}})
    return {'version': STATISTICS_VERSION, 'counts': counts, 'scopes': scopes}


def write_statistics(path, records):
    """Keep derived statistics inside the release index, covered by its existing SHA-256 manifest."""
    statistics = compile_statistics(records)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE document_runtime (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        db.execute('INSERT INTO document_runtime VALUES (?,?)', ('lexical', json.dumps(
            statistics, ensure_ascii=False, separators=(',', ':'))))


@dataclass
class KeywordData:
    texts: dict
    counts: dict
    postings: dict
    idf: dict
    normalized_texts: dict


@dataclass
class SearchScope:
    records: dict
    allowed: frozenset
    keywords: KeywordData


@dataclass
class SearchRelease:
    folder: Path
    scopes: dict
    signature: tuple
    size: int = 0

    def scope(self, category):
        return self.scopes.get(category, SearchScope({}, frozenset(), KeywordData({}, {}, {}, {}, {})))


def restrict_scope(scope, document_ids):
    """Recompute only visible IDF/postings using cached counts, never another user's words."""
    if document_ids is None:
        return scope
    ids = frozenset(key for key, row in scope.records.items()
                    if row['source']['document_id'] in document_ids)
    if ids == scope.allowed:
        return scope
    counts = {key: scope.keywords.counts[key] for key in ids}
    postings = defaultdict(list)
    for key in sorted(ids):
        for term in counts[key]:
            postings[term].append(key)
    total = len(ids)
    keywords = KeywordData(
        {key: scope.keywords.texts[key] for key in ids}, counts,
        {term: frozenset(keys) for term, keys in postings.items()},
        {term: math.log(1 + (total-len(keys)+.5)/(len(keys)+.5)) for term, keys in postings.items()},
        {key: scope.keywords.normalized_texts[key] for key in ids})
    return SearchScope({key: scope.records[key] for key in ids}, ids, keywords)


def signature(paths):
    """Stat immutable artifacts cheaply; normal replacement or modification forces full revalidation."""
    result = []
    for path in paths:
        if not path.exists():
            result.append(None)
            continue
        stat = path.stat()
        result.append((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    return tuple(result)


def retained_size(value):
    """Count retained Python containers once, including objects shared between category views."""
    pending, seen, size = [value], set(), 0
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        size += sys.getsizeof(item)
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (tuple, list, set, frozenset)):
            pending.extend(item)
        elif hasattr(item, '__dict__'):
            pending.append(vars(item))
    return size


def _load_statistics(index, sidecar, identity, records):
    with closing(sqlite3.connect(index.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='document_runtime'").fetchone():
            row = db.execute("SELECT payload FROM document_runtime WHERE key='lexical'").fetchone()
            if row:
                payload = json.loads(row[0])
                if payload.get('version') == STATISTICS_VERSION:
                    return payload
    # Old releases stay byte-for-byte intact. Their derived migration artifact is reusable after restart.
    if sidecar.exists():
        try:
            saved = load(sidecar)
            if saved['identity'] == identity and sha(encode(saved['payload'])) == saved['payload_hash']:
                return saved['payload']
        except (ValueError, KeyError, TypeError):
            pass
    payload = compile_statistics(records)
    saved = {'identity': identity, 'payload': payload, 'payload_hash': sha(encode(payload))}
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=sidecar.parent, delete=False) as temp:
        staging = Path(temp.name)
        temp.write(encode(saved))
    try:
        staging.replace(sidecar)
    finally:
        staging.unlink(missing_ok=True)
    return payload


class DocumentSearchCache:
    def __init__(self, max_entries=4, max_bytes=512*1024*1024):
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._entries, self._pending = OrderedDict(), {}
        self._lock = RLock()
        self._bytes = 0
        self.hits = self.loads = 0

    def get(self, store, row, materialize):
        folder = store.directory/'releases'/row['id']
        identity = {'bundle_hash': row['bundle_hash'], 'index_hash': row['index_hash'],
                    'version': STATISTICS_VERSION}
        sidecar = store.directory/'search-cache'/(row['id']+'-'+sha(encode(identity))[:16]+'.json')
        paths = (folder/'bundle.json', folder/'index.sqlite', sidecar)
        current = signature(paths)
        cache_key = (str(store.directory.resolve()), row['id'], row['bundle_hash'], row['index_hash'], STATISTICS_VERSION)
        flight = (cache_key, current)
        with self._lock:
            cached = self._entries.get(cache_key)
            if cached and cached.signature == current:
                self._entries.move_to_end(cache_key)
                self.hits += 1
                return cached
            future = self._pending.get(flight)
            owner = future is None
            if owner:
                future = self._pending[flight] = Future()
        if not owner:
            return future.result()
        try:
            # Integrity checks are required once per unchanged release, never skipped for changed files.
            if file_digest(paths[0]) != row['bundle_hash'] or file_digest(paths[1]) != row['index_hash']:
                raise ValueError('Document release integrity check failed')
            records = materialize(load(paths[0]))
            payload = _load_statistics(paths[1], sidecar, identity, records)
            # Reuse repeated boilerplate and normalize once, rather than once per term and target.
            text_pool, texts = {}, {}
            for key, record in records.items():
                text = record.get('article', record['title'])+'\n'+record['text']
                texts[key] = text_pool.setdefault(text, text)
            normalized_pool = {text: literal(text) for text in text_pool}
            normalized = {key: normalized_pool[text] for key, text in texts.items()}
            canonical_ids = {key: key for key in records}
            scopes = {}
            for item in payload['scopes']:
                if not set(item['ids']) <= records.keys():
                    raise ValueError('Statistics do not match the document release')
                ids = [canonical_ids[key] for key in item['ids']]
                scoped = records if item['category'] is None else {key: records[key] for key in ids}
                scopes[item['category']] = SearchScope(scoped, frozenset(ids), KeywordData(
                    {key: texts[key] for key in ids}, {key: payload['counts'][key] for key in ids},
                    # Posting lists share the canonical ID strings instead of retaining JSON duplicates.
                    {term: frozenset(canonical_ids[key] for key in keys)
                     for term, keys in item['postings'].items()}, item['idf'],
                    {key: normalized[key] for key in ids}))
            final = signature(paths)
            if current[:2] != final[:2]:
                raise ValueError('Document release changed while loading')
            cached = SearchRelease(folder, scopes, final)
            cached.size = retained_size(cached)
            with self._lock:
                old = self._entries.pop(cache_key, None)
                if old:
                    self._bytes -= old.size
                self.loads += 1
                if cached.size <= self.max_bytes and self.max_entries > 0:
                    while self._entries and (len(self._entries) >= self.max_entries or
                                              self._bytes+cached.size > self.max_bytes):
                        _, removed = self._entries.popitem(last=False)
                        self._bytes -= removed.size
                    self._entries[cache_key] = cached
                    self._bytes += cached.size
            future.set_result(cached)
            return cached
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with self._lock:
                self._pending.pop(flight, None)

    def clear(self, root=None):
        with self._lock:
            for key in list(self._entries):
                if root is None or Path(key[0]).is_relative_to(Path(root).resolve()):
                    self._bytes -= self._entries.pop(key).size

    def info(self):
        with self._lock:
            return {'entries':len(self._entries), 'bytes':self._bytes, 'hits':self.hits, 'loads':self.loads}


# Initialized without network access; the executable service applies its Nacos snapshot.
DOCUMENT_CACHE = DocumentSearchCache(4, 512*1024*1024)
