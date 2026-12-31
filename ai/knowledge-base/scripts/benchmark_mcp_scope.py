"""用临时发布和真实 MCP 路由核对授权查询；无需启动服务或读取用户空间。"""

import argparse
import hashlib
import json
import logging
import shutil
import statistics
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi import FastAPI
from fastapi.testclient import TestClient


def prepare(root, size):
    from kb_core import write
    from kb_document_search import materialize
    from kb_document_runtime import write_statistics
    from kb_documents import file_digest, library
    from kb_retrieval import BM25Index

    # 20 份文档，每份 1/50/500 块。混合重复词和单次出现的查询标识。
    docs = {}
    for n in range(20):
        key, title = f'd{n}', f'Guide {n}'
        blocks = {}
        for i in range(size):
            text = (f'Railway operations route{n} carriage{i} platform{i%130} booking service. '
                    f'Contact case{n}x{i} regarding boarding procedures or support desk ticket{(n+i)%37}.')
            blocks[f'b{i}'] = dict(title=f'Case {i}', text=text, locator={'line': i+1})
        source = dict(id=key, document_id=key, number=1, filename=key, title=title, category='A' if n%2 else 'B',
                      tags=[], source_url=None, digest=hashlib.sha256(title.encode()).hexdigest())
        docs[key] = dict(source=source, blocks=blocks, run_id=key, concepts={})
    with library(root, 'team', create=True) as store, store.db:
        store.db.executemany("INSERT INTO documents(id) VALUES (?)", ((k,) for k in docs))
        folder = store.directory/'releases'/'snap'
        write(folder/'bundle.json', docs)
        records = materialize(docs)
        BM25Index.build_documents(folder/'index.sqlite', ((k, r['title'], r['text']) for k, r in records.items()), aliases={})
        write_statistics(folder/'index.sqlite', records)
        store.db.execute("INSERT INTO releases(id,created_at,bundle_hash,index_hash) VALUES ('snap','fixed',?,?)",
                         (file_digest(folder/'bundle.json'), file_digest(folder/'index.sqlite')))
    return docs


@asynccontextmanager
async def lifespan(app):
    async with app.state.mcp_manager.run():
        yield


def run(root, size):
    from kb_access import AccessStore
    from kb_document_runtime import DOCUMENT_CACHE
    from kb_http_access import install_access
    from kb_mcp_transport import install_mcp

    access = AccessStore(root)
    docs = prepare(root, size)
    headers = {}
    for actor in ('reader', 'owner'):
        access.create_principal(actor)
        access.grant_space(actor, 'team')
        headers[actor] = {'Authorization': 'Bearer '+access.issue(actor)['token'],
                          'Accept': 'application/json, text/event-stream'}
    with access.connect() as db:
        db.executemany("INSERT INTO document_access VALUES ('team',?,'owner',?)",
                       ((k, 'private' if k == 'd0' else 'space') for k in docs))
    app = FastAPI(lifespan=lifespan)
    install_access(app, access)
    install_mcp(app, access)
    cases = {'sparse': ('reader', 'kb_ask', dict(question='case3x0')),
             'empty': ('reader', 'kb_ask', dict(question='unknown_term_xyz')),
             'broad': ('reader', 'semantic_search', dict(query='boarding')),
             'filtered': ('reader', 'kb_ask', dict(question='case2x0', category='B')),
             'full': ('owner', 'kb_ask', dict(question='case3x0')),
             'status': ('reader', 'kb_status', {})}
    results = {}
    with TestClient(app) as client:
        for name, (actor, tool, args) in cases.items():
            times = []
            for attempt in range(-1, 11):
                start = perf_counter()
                response = client.post('/mcp', headers=headers[actor], json={
                    'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                    'params': {'name': tool, 'arguments': {'space': 'team', **args}}})
                body = response.json()
                elapsed = (perf_counter()-start)*1000
                # 仅排除变化的计时字段；同时核对 MCP 文本和结构化消息。
                reply = body['result']
                value = reply['structuredContent']
                if reply['isError'] or value != json.loads(reply['content'][0]['text']):
                    raise ValueError("MCP response mismatch")
                value['execution'].pop('elapsed_ms')
                value['data'].pop('retrieval_elapsed_ms', None)
                if actor == 'reader' and any(c['document_id'] == 'd0' for c in value['data'].get('citations', [])):
                    raise ValueError("Private citation")
                if attempt == -1:
                    expected = value
                elif value != expected:
                    raise ValueError("Inconsistent responses")
                else:
                    times.append(elapsed)
            results[name] = dict(times=times, output=expected)
            print(size*20, name, statistics.median(times), flush=True)
    DOCUMENT_CACHE.clear(root)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='待测 knowledge-base 目录')
    parser.add_argument('output', type=Path)
    parser.add_argument('--compare', type=Path)
    args = parser.parse_args()
    logging.disable(logging.INFO)
    if args.output.exists():
        raise ValueError('Choose a new output file')
    # 包括分词器临时缓存也留在副本，不导入默认业务实例。
    with TemporaryDirectory() as temp:
        base = Path(temp)
        shutil.copytree(args.source/'scripts', base/'scripts', ignore=shutil.ignore_patterns('__pycache__'))
        sys.path.insert(0, str(base/'scripts'))
        data = {str(n): run(base/str(n), n) for n in (1, 50, 500)}
        with args.output.open('x') as file:
            json.dump(data, file)
        if args.compare:
            previous = json.loads(args.compare.read_text())
            for size, group in data.items():
                for name, case in group.items():
                    if previous[size][name]['output'] != case['output']:
                        raise ValueError(f'Mismatch: {size} / {name}')
