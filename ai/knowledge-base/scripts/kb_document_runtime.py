"""Versioned document search data: publish-time statistics and a bounded, thread-safe release cache."""

import json
import sqlite3
import sys
import tempfile
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Mapping
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

from kb_core import encode, load, sha
from kb_documents import file_digest
from kb_lexical import lexical_terms
from kb_keywords import lexical_idf, lexical_statistics, literal

# Bump when tokenization or the statistics format changes; never reuse incompatible derived data.
STATISTICS_VERSION = "document-lexical-1"


def compile_statistics(records):
    """Compute each source's word counts once and scope-specific IDF using the original formula."""
    counts, groups = {}, {None: []}
    for key, row in sorted(records.items()):
        counts[key] = dict(Counter(lexical_terms(row.get('article', row['title']) + '\n' + row['text'])))
        groups[None].append(key)
        groups.setdefault(row['source']['category'], []).append(key)
    scopes = []
    for category, ids in groups.items():
        postings, idf = lexical_statistics(counts, ids)
        scopes.append({'category': category, 'ids': ids, 'postings': postings, 'idf': idf})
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
    texts: Mapping
    counts: Mapping
    postings: Mapping
    idf: Mapping
    normalized_texts: Mapping


@dataclass
class SearchScope:
    records: Mapping
    allowed: frozenset
    keywords: KeywordData
    by_document: dict | None = None


@dataclass
class SearchRelease:
    folder: Path
    scopes: dict
    signature: tuple
    size: int = 0
    paths: tuple = ()

    def __post_init__(self):
        # 只保留发布快照中的反向文档关系；目标块失效时由 None 触发整条依赖链失效。
        records = self.scopes[None].records
        self.dependents = defaultdict(set)
        # 每份发布只建一次文档到原文块的映射，根空间和分类共用，纳入原 LRU 容量计量。
        by_document = defaultdict(list)
        for key, record in records.items():
            owner = record['source']['document_id']
            by_document[owner].append(key)
            for edge in record['references']:
                target = records.get(edge['target'])
                dependency = target['source']['document_id'] if target else None
                if dependency != owner:
                    self.dependents[dependency].add(owner)

        for scope in self.scopes.values():
            scope.by_document = by_document

    def visible_documents(self, allowed):
        """Start from inaccessible targets and propagate to each dependent at most once."""
        blocked = self.dependents.keys() - allowed
        pending = list(blocked)
        while pending:
            for document in self.dependents.get(pending.pop(), ()):
                if document not in blocked:
                    blocked.add(document)
                    pending.append(document)
        return allowed - blocked if blocked else allowed

    def scope(self, category):
        return self.scopes.get(category, SearchScope({}, frozenset(), KeywordData({}, {}, {}, {}, {})))


@dataclass(eq=False)
class _VisibleBlocks(Mapping):
    """只读视图：访问原文或统计都须经过本次请求的块级授权。"""

    source: Mapping
    allowed: frozenset

    def __getitem__(self, key):
        if key not in self.allowed:
            raise KeyError(key)
        return self.source[key]

    def __iter__(self):
        return iter(self.allowed)

    def __len__(self):
        return len(self.allowed)


@dataclass(eq=False)
class _VisibleTerms(Mapping):
    """只计算实际用到的词；私有文档独有的词不出现在视图中。"""

    source: Mapping
    allowed: frozenset
    idf: bool = False
    all_blocks: frozenset | None = None
    values_by_term: dict = field(default_factory=dict)

    def __getitem__(self, term):
        if term not in self.values_by_term:
            matches = self.source[term]
            if not self.idf:
                # 发布加载时已验证与整个分类完全相同的倒排集合，不必再遍历全库做交集。
                matches = self.allowed if matches is self.all_blocks else matches & self.allowed
            if not matches:
                raise KeyError(term)
            self.values_by_term[term] = lexical_idf(len(self.allowed), len(matches)) if self.idf else matches
        return self.values_by_term[term]

    def __iter__(self):
        return (term for term in self.source if term in self)

    def __len__(self):
        return sum(1 for _ in self)


def restrict_scope(scope, document_ids):
    """权限范围不跨请求保存；分类与文档授权取交集后再做召回。"""
    if document_ids is None or not scope.allowed:
        return scope
    docs = frozenset(document_ids)
    if scope.by_document is None:
        ids = frozenset(k for k, r in scope.records.items() if r['source']['document_id'] in docs)
    else:
        # 发布时已将每个块归到唯一文档。只遍历较少的一侧；两条路径都以当前分类为上界。
        if len(docs) * 2 > len(scope.by_document):
            excluded = scope.by_document.keys() - docs
            if not excluded:
                return scope
            ids = scope.allowed.difference(*(scope.by_document[doc] for doc in excluded))
        else:
            ids = scope.allowed.intersection(key for doc in docs for key in scope.by_document.get(doc, ()))
    if ids == scope.allowed:
        return scope
    original = scope.keywords
    postings = _VisibleTerms(original.postings, ids, all_blocks=scope.allowed)
    keywords = KeywordData(_VisibleBlocks(original.texts, ids), _VisibleBlocks(original.counts, ids),
                           postings, _VisibleTerms(postings, ids, idf=True),
                           _VisibleBlocks(original.normalized_texts, ids))
    return SearchScope(_VisibleBlocks(scope.records, ids), ids, keywords)


def signature(paths, *, follow_symlinks=True):
    """Stat immutable artifacts cheaply; normal replacement or modification forces full revalidation."""
    result = []
    for path in paths:
        try:
            stat = path.stat(follow_symlinks=follow_symlinks)
        except (FileNotFoundError, NotADirectoryError):
            result.append(None)
            continue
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
                allowed = frozenset(ids)
                postings = {}
                for term, keys in item['postings'].items():
                    matches = frozenset(canonical_ids[key] for key in keys)
                    # 复用原范围而非仅比较长度，避免把其他分类的同大小集合误当作本分类。
                    postings[term] = allowed if matches == allowed else matches
                scopes[item['category']] = SearchScope(scoped, allowed, KeywordData(
                    {key: texts[key] for key in ids}, {key: payload['counts'][key] for key in ids},
                    postings, item['idf'],
                    {key: normalized[key] for key in ids}))
            final = signature(paths)
            if current[:2] != final[:2]:
                raise ValueError('Document release changed while loading')
            cached = SearchRelease(folder, scopes, final, paths=paths)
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
