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
from kb_document_runtime import DOCUMENT_CACHE, DocumentSearchCache, SearchRelease, SearchScope
from kb_document_search import materialize, publish_demo, search_documents
from kb_documents import file_digest, library
from kb_keywords import SAG2KeywordExpander
from kb_retrieval import BM25Index


class VisibilityTest(TestCase):
    def test_missing_block_hidden_dependencies_and_cycles(self):
        # 引用按块定位、按整份文档收回；断链与隐藏来源都要传播，完好的环不应误删。
        edges = {'source': [], 'a1': ['a2'], 'a2': ['source'], 'b': ['a1', 'c'], 'c': ['b'],
                 'd': ['missing'], 'e': ['d'], 'good': []}
        records = {block: {'source': {'document_id': block[0] if block in ('a1', 'a2') else block},
                           'references': [{'target': target} for target in targets]}
                   for block, targets in edges.items()}
        release = SearchRelease(Path('.'), {None: SearchScope(records, frozenset(records), None)}, ())
        granted = frozenset({'source', 'a', 'b', 'c', 'd', 'e', 'good', 'draft'})
        self.assertEqual(release.visible_documents(granted), granted - {'d', 'e'})
        self.assertEqual(release.visible_documents(granted - {'source'}), {'good', 'draft'})
        self.assertEqual(release.visible_documents(granted - {'b'}), {'source', 'a', 'good', 'draft'})
        self.assertEqual(release.visible_documents(granted), granted - {'d', 'e'})

    def test_large_bm25_scope_is_replaced_before_each_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'index.sqlite'
            BM25Index.build_documents(path, ((str(i), 'reference', 'manual') for i in range(3)))
            index = BM25Index(path, read_only=True)
            try:
                # 权限规模可以超过 SQLite 绑定参数上限。同分时先过滤，再按 ID 截断。
                scope = frozenset(str(i) for i in range(1, 40000))
                self.assertEqual(index.search('reference', scope, 1)[0]['id'], '1')
                self.assertFalse(index.search('reference', set(), 1))
                self.assertEqual(index.search('reference', {'2'}, 1)[0]['id'], '2')
            finally:
                index.close()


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

    def test_partial_visibility_matches_full_recount_and_keeps_hidden_terms_out(self):
        from kb_document_runtime import restrict_scope

        other, _ = self.publish('# Companion\nQ-910 also applies to loyalty.', category='Support')
        hidden, latest = self.publish('# Hidden\nPrivateOrion mentions Q-910 and Vega.')
        cached = DOCUMENT_CACHE.get(self.store, self.row(latest), materialize)
        docs = {self.version['document_id'], other['document_id']}
        for category in (None, 'Guides', 'Support', 'absent'):
            scope = cached.scope(category)
            ids = frozenset(k for k, row in scope.records.items() if row['source']['document_id'] in docs)
            # 新旧统计都用实际可见原文；文档授权与分类必须同时成立。
            visible = restrict_scope(scope, docs)
            self.assertEqual(visible.allowed, ids)
            self.assertEqual(set(visible.records), ids)
            expected = SAG2KeywordExpander(None, scope.records, ids)
            for field in ('texts', 'counts', 'postings', 'idf'):
                self.assertEqual(getattr(expected, field), getattr(visible.keywords, field))
            self.assertNotIn('privateorion', visible.keywords.idf)
            self.assertNotIn('privateorion', visible.keywords.postings)
            for key in scope.allowed - ids:
                self.assertNotIn(key, visible.records)
                self.assertNotIn(key, visible.keywords.normalized_texts)
        # 切换授权不能复用另一个请求的词频；单次检索没有重算全部词的必要。
        with patch('kb_document_runtime.lexical_statistics', side_effect=AssertionError('recounted')):
            self.assertFalse(self.ask('PrivateOrion', document_ids=docs)['citations'])
            self.assertTrue(self.ask('PrivateOrion', document_ids={hidden['document_id']})['citations'])
            self.assertFalse(self.ask('PrivateOrion', document_ids=docs)['citations'])

    def test_common_terms_never_expand_beyond_category_or_visible_documents(self):
        from kb_document_runtime import restrict_scope

        # 共同词覆盖整个分类，稀有词只在被排除的文档中出现。另一个分类也含相同的共同词。
        documents = []
        for category, term in [('shared', 'Maple'), ('shared', 'Lake'), ('other', 'Hill')]:
            version, latest = self.publish(f'# Orbit\nOrbit {term} reference.', category=category)
            documents.append(version['document_id'])
        release = DOCUMENT_CACHE.get(self.store, self.row(latest), materialize)
        scope = release.scope('shared')
        for granted in ({documents[0]}, {documents[0], documents[2], self.version['document_id']},
                        {documents[1]}, set()):
            visible = restrict_scope(scope, granted)
            expected = {k for k, row in scope.records.items() if row['source']['document_id'] in granted}
            self.assertEqual(visible.allowed, expected)
            self.assertEqual(visible.keywords.postings.get('orbit', set()), expected)
            self.assertNotIn('hill', visible.keywords.idf)
            if documents[1] not in granted:
                self.assertNotIn('lake', visible.keywords.postings)

    def test_publication_changes_latest_results_without_changing_a_pinned_release(self):
        first = self.ask()
        _, newer = self.publish('# Vega\nVega now follows Q-820.', document=self.version['document_id'])
        latest = self.ask()
        historical = self.ask(release_id=self.release)
        self.assertEqual(latest['release_id'], newer)
        self.assertIn('Q-820', str(latest['citations']))
        self.assertEqual(historical['citations'], first['citations'])

    def test_authorized_read_pins_release_and_rejects_concurrent_publication(self):
        from kb_access import AccessDenied, AccessStore, bootstrap
        from kb_mcp_transport import ToolService

        access = AccessStore(self.root)
        admin = access.authenticate(bootstrap(self.root)['token'])
        service = ToolService(access)

        def publish_between_authorization_and_search(*args, **options):
            # 用另一个目录连接在选版后发布同一文档的新版本，文档授权集合保持不变。
            self.publish('# Vega\nVega now uses Q-820.', document=self.version['document_id'])
            result = search_documents(*args, **options)
            self.assertEqual(result['release_id'], self.release)
            return result

        with patch('kb_mcp_transport.search_documents', publish_between_authorization_and_search):
            with self.assertRaisesRegex(AccessDenied, 'release changed'):
                service.search(admin, 'manuals', 'Vega')
        self.assertIn('Q-820', str(service.search(admin, 'manuals', 'Vega')['citations']))

    def test_search_rechecks_authorization_after_collecting_citations(self):
        from kb_access import AccessDenied, AccessStore, bootstrap
        from kb_mcp_transport import ToolService

        access = AccessStore(self.root)
        owner = access.authenticate(bootstrap(self.root)['token'])
        access.create_principal('reader')
        access.grant_space('reader', 'manuals')
        reader = access.authenticate(access.issue('reader')['token'])
        doc = self.version['document_id']
        access.set_visibility(owner, 'manuals', doc, 'space')
        service = ToolService(access)

        def revoke_after_search(*args, **kwargs):
            result = search_documents(*args, **kwargs)
            self.assertTrue(result['citations'])
            access.set_visibility(owner, 'manuals', doc, 'private')
            return result

        # 已有结果也要在返回前整体复查；误带非授权文档的引文同样不能放行。
        with patch('kb_mcp_transport.search_documents', revoke_after_search), self.assertRaises(AccessDenied):
            service.search(reader, 'manuals', 'Vega')
        with patch('kb_mcp_transport.search_documents', return_value={'citations': [{'document_id': doc}]}), \
                self.assertRaises(AccessDenied):
            service.search(reader, 'manuals', 'Vega')

    def test_tool_call_observes_external_revocation_after_search_and_keeps_both_audits(self):
        from kb_access import AccessDenied, AccessStore, bootstrap
        from kb_mcp_transport import ToolService

        access = AccessStore(self.root)
        external = AccessStore(self.root)
        owner = external.authenticate(bootstrap(self.root)['token'])
        external.create_principal('reader')
        external.grant_space('reader', 'manuals')
        reader = access.authenticate(external.issue('reader')['token'])
        external.set_visibility(owner, 'manuals', self.version['document_id'], 'space')
        service = ToolService(access)

        def revoke(*args, **kwargs):
            result = search_documents(*args, **kwargs)
            self.assertTrue(result['citations'])
            # 别的连接在响应产生前就要看见已提交的审计，也必须能立刻完成撤权。
            with external.connect() as db:
                events = db.execute("SELECT action FROM audit_events WHERE principal='reader'").fetchall()
            self.assertCountEqual([row[0] for row in events], ['tool.kb_ask', 'knowledge.search'])
            external.revoke(owner, reader.credential_id)
            return result

        with patch('kb_mcp_transport.search_documents', revoke), self.assertRaisesRegex(AccessDenied, 'Authorization changed'):
            service.call(reader, 'kb_ask', {'space': 'manuals', 'question': 'Vega'})
        self.assertEqual(service.call(owner, 'kb_status', {'space': 'manuals'})['data']['documents'], 1)

    def test_status_rechecks_visibility_even_without_citations(self):
        from kb_access import AccessDenied, AccessStore, bootstrap
        from kb_mcp_transport import ToolService

        access = AccessStore(self.root)
        owner = access.authenticate(bootstrap(self.root)['token'])
        access.create_principal('reader')
        access.grant_space('reader', 'manuals')
        reader = access.authenticate(access.issue('reader')['token'])
        document = self.version['document_id']
        access.set_visibility(owner, 'manuals', document, 'space')
        service = ToolService(access)
        visible = access.visible_documents

        def revoke_after_read(*args):
            granted = visible(*args)
            if document in granted:
                access.set_visibility(owner, 'manuals', document, 'private')
            return granted

        with patch.object(access, 'visible_documents', revoke_after_read):
            with self.assertRaisesRegex(AccessDenied, 'authorization changed'):
                service.status(reader, 'manuals')
        self.assertEqual(service.status(reader, 'manuals')['documents'], 0)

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
