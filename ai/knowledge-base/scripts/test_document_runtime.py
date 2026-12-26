"""Prove cached search preserves isolation, integrity, migration, and publication semantics."""

import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from kb_core import load
from kb_document_icm import check_draft, prepare
from kb_document_runtime import DOCUMENT_CACHE, DocumentSearchCache
from kb_document_search import materialize, publish_demo, search_documents
from kb_documents import file_digest, library
from kb_keywords import SAG2KeywordExpander
from kb_retrieval import BM25Index


class DocumentRuntimeTest(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        context = library(self.root, 'manuals', create=True)
        self.store = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.addCleanup(DOCUMENT_CACHE.clear, self.root)
        self.version, self.release = self.publish('# Vega\nVega follows Q-910.\n## Q-910\nQ-910 coverage lasts five months.')

    def publish(self, text, category='Guides', document=None):
        version = self.store.upload('guide.md', BytesIO(text.encode()), document_id=document, category=category)
        draft = prepare(self.store, version['id'])
        check_draft(self.store, draft['run_id'])
        release = publish_demo(self.store, draft['run_id'])['release_id']
        return version, release

    def row(self, release=None):
        return self.store.db.execute('SELECT * FROM releases WHERE id=?', (release or self.release,)).fetchone()

    def ask(self, question='Vega', **options):
        return search_documents(self.store, question, **options)

    def test_published_statistics_do_not_require_corpus_tokenization_on_load(self):
        with patch('kb_document_runtime.compile_statistics', side_effect=AssertionError('recomputed')):
            result = self.ask()
        self.assertEqual(len(result['citations']), 2)
        with sqlite3.connect(self.store.directory/'releases'/self.release/'index.sqlite') as db:
            self.assertTrue(db.execute("SELECT 1 FROM document_runtime WHERE key='lexical'").fetchone())

    def test_warm_query_does_not_rehash_reload_or_materialize_the_corpus(self):
        before = self.ask()
        with patch('kb_document_runtime.file_digest', side_effect=AssertionError('rehashed')), \
             patch('kb_document_runtime.load', side_effect=AssertionError('reloaded')), \
             patch('kb_document_search.materialize', side_effect=AssertionError('materialized')), \
             patch('kb_document_runtime.compile_statistics', side_effect=AssertionError('recomputed')), \
             patch('kb_keywords.literal', side_effect=AssertionError('renormalized corpus')):
            after = self.ask()
        before.pop('retrieval_elapsed_ms')
        after.pop('retrieval_elapsed_ms')
        self.assertEqual(before, after)

    def test_category_statistics_match_the_original_constructor(self):
        self.publish('# Vega extension\nVega has additional support.', category='Support')
        row = self.store.db.execute('SELECT * FROM releases ORDER BY seq DESC LIMIT 1').fetchone()
        cached = DOCUMENT_CACHE.get(self.store, row, materialize)
        for category in (None, 'Guides', 'Support'):
            scope = cached.scope(category)
            index = BM25Index(cached.folder/'index.sqlite', aliases={}, read_only=True)
            try:
                original = SAG2KeywordExpander(index, scope.records, scope.allowed)
                self.assertEqual(original.texts, scope.keywords.texts)
                self.assertEqual(original.counts, scope.keywords.counts)
                self.assertEqual(original.postings, scope.keywords.postings)
                self.assertEqual(original.idf, scope.keywords.idf)
            finally:
                index.close()
        self.assertFalse(self.ask(category='absent')['citations'])

    def test_publication_changes_latest_results_without_changing_a_pinned_release(self):
        first = self.ask()
        _, newer = self.publish('# Vega\nVega now follows Q-820.', document=self.version['document_id'])
        latest = self.ask()
        historical = self.ask(release_id=self.release)
        self.assertEqual(latest['release_id'], newer)
        self.assertIn('Q-820', str(latest['citations']))
        self.assertEqual(historical['citations'], first['citations'])

    def test_changed_bundle_and_index_are_revalidated_even_when_cached(self):
        self.ask()
        folder = self.store.directory/'releases'/self.release
        for name in ('bundle.json', 'index.sqlite'):
            path = folder/name
            original = path.read_bytes()
            path.write_bytes(original+b' ')
            with self.assertRaisesRegex(ValueError, 'integrity'):
                self.ask()
            path.write_bytes(original)
            self.assertTrue(self.ask()['citations'])

    def test_callers_cannot_mutate_cached_citations(self):
        first = self.ask()
        first['citations'][0]['tags'].append('changed')
        first['citations'][0]['concepts'][0]['title'] = 'changed'
        first['citations'][0]['sources'][0]['locator']['line_start'] = 999
        next_result = self.ask()
        self.assertNotIn('changed', str(next_result['citations']))
        self.assertNotEqual(next_result['citations'][0]['sources'][0]['locator']['line_start'], 999)

    def test_old_index_migrates_once_without_rewriting_release_files(self):
        folder = self.store.directory/'releases'/self.release
        with sqlite3.connect(folder/'index.sqlite') as db:
            db.execute('DROP TABLE document_runtime')
        with self.store.db:
            self.store.db.execute('UPDATE releases SET index_hash=? WHERE id=?',
                                 (file_digest(folder/'index.sqlite'), self.release))
        original_hashes = [file_digest(folder/name) for name in ('bundle.json','index.sqlite')]
        self.ask()
        DOCUMENT_CACHE.clear(self.root)
        with patch('kb_document_runtime.compile_statistics', side_effect=AssertionError('recomputed')):
            self.assertTrue(self.ask()['citations'])
        self.assertEqual(original_hashes, [file_digest(folder/name) for name in ('bundle.json','index.sqlite')])

    def test_modified_legacy_statistics_are_rebuilt_from_verified_originals(self):
        folder = self.store.directory/'releases'/self.release
        with sqlite3.connect(folder/'index.sqlite') as db:
            db.execute('DROP TABLE document_runtime')
        with self.store.db:
            self.store.db.execute('UPDATE releases SET index_hash=? WHERE id=?',
                                 (file_digest(folder/'index.sqlite'), self.release))
        original = self.ask()
        sidecar = next((self.store.directory/'search-cache').glob('*.json'))
        saved = load(sidecar)
        saved['payload']['scopes'][0]['idf'] = {}
        sidecar.write_text(json.dumps(saved))
        again = self.ask()
        self.assertEqual(original['citations'], again['citations'])
        self.assertTrue(load(sidecar)['payload']['scopes'][0]['idf'])

    def test_lru_eviction_and_byte_budget_do_not_return_wrong_snapshots(self):
        cache = DocumentSearchCache(max_entries=1)
        cache.get(self.store, self.row(), materialize)
        _, second = self.publish('# Second\nUnrelated source.')
        cache.get(self.store, self.row(second), materialize)
        self.assertEqual(cache.info()['entries'], 1)
        cache.get(self.store, self.row(), materialize)
        self.assertEqual(cache.info()['loads'], 3)
        tiny = DocumentSearchCache(max_bytes=1)
        self.assertTrue(tiny.get(self.store, self.row(), materialize).scope(None).records)
        self.assertEqual(tiny.info()['entries'], 0)

    def test_parallel_queries_share_one_cold_load_and_independent_sqlite_connections(self):
        entered, resume = Event(), Event()
        original = materialize

        def slow_materialize(documents):
            entered.set()
            self.assertTrue(resume.wait(5))
            return original(documents)

        def request():
            with library(self.root, 'manuals') as store:
                return search_documents(store, 'Vega')['citations']

        with patch('kb_document_search.materialize', side_effect=slow_materialize) as compile_mock:
            with ThreadPoolExecutor(max_workers=4) as workers:
                jobs = [workers.submit(request) for _ in range(4)]
                self.assertTrue(entered.wait(5))
                resume.set()
                results = [job.result(10) for job in jobs]
        self.assertEqual(compile_mock.call_count, 1)
        self.assertTrue(all(r == results[0] for r in results))

    def test_bad_release_does_not_prevent_api_startup_or_serve_stale_evidence(self):
        import importlib.util
        import sys
        if not importlib.util.find_spec('fastapi') or not importlib.util.find_spec('httpx'):
            self.skipTest('Install requirements-documents.txt for API integration')
        from kb_core import ROOT
        sys.path.insert(0, str(ROOT))
        from fastapi.testclient import TestClient
        from document_server import create_app

        self.ask()
        path = self.store.directory/'releases'/self.release/'bundle.json'
        path.write_bytes(path.read_bytes()+b' ')
        with patch('document_server.logging.getLogger'):
            from document_test_support import management_client
            with management_client(self.root) as client:
                self.assertEqual(client.get('/kb-api/spaces').status_code, 200)
                failed = client.post('/kb-api/manuals/search', json={'question':'Vega'})
                self.assertEqual(failed.status_code, 400)
                self.assertIn('integrity', failed.json()['detail'])
