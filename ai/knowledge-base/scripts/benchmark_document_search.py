"""Freeze document releases and compare retrieval results and full-call latency across code versions."""

import argparse
import copy
import hashlib
import json
import math
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

PROJECT = Path(__file__).resolve().parents[1]


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value):
    # Only measured durations are excluded; evidence, order, scores and hop traces must match.
    if isinstance(value, dict):
        return {k: canonical(v) for k, v in value.items() if k not in {"retrieval_elapsed_ms"}}
    if isinstance(value, list):
        return [canonical(v) for v in value]
    return value


def freeze(directory):
    if directory.exists():
        raise ValueError("Choose a new experiment directory; previous measurements are immutable")
    baseline = directory / "baseline"
    shutil.copytree(PROJECT / "scripts", baseline / "scripts", ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(PROJECT / "kb.py", baseline / "kb.py")
    sys.path.insert(0, str(baseline / 'scripts'))
    from kb_document_search import materialize
    from kb_documents import library
    from kb_retrieval import BM25Index

    corpus = directory / "corpus"
    releases, datasets = {}, []
    for original in sorted((PROJECT / "library").glob("*/catalog.sqlite")):
        target = corpus / "library" / original.parent.name
        target.mkdir(parents=True)
        with sqlite3.connect(original) as source, sqlite3.connect(target / "catalog.sqlite") as dest:
            source.backup(dest)
            row = dest.execute("SELECT id FROM releases ORDER BY seq DESC LIMIT 1").fetchone()
        if not row:
            continue
        release = row[0]
        folder = target / "releases" / release
        shutil.copytree(original.parent / "releases" / release, folder)
        documents = json.loads((folder / "bundle.json").read_text())
        datasets.append({"space": original.parent.name, "release": release, "synthetic": False,
                         "documents": len(documents), "blocks": sum(len(d['blocks']) for d in documents.values())})
        releases[original.parent.name] = release

    # Scaling fixtures duplicate frozen originals only in this isolated experiment, never the user's library.
    source_docs = json.loads((corpus / 'library/rail-demo/releases' / releases['rail-demo'] / 'bundle.json').read_text())
    unit = sum(len(d['blocks']) for d in source_docs.values())
    for size in (1000, 10000):
        space, release = f"scale-{size}", f"frozen-{size}"
        cloned = {}
        for replica in range(math.ceil(size / unit)):
            ids = {d['source']['id']: hashlib.sha256(f"{replica}:{d['source']['id']}".encode()).hexdigest()[:32]
                   for d in source_docs.values()}
            for doc in source_docs.values():
                item = copy.deepcopy(doc)
                source = item['source']
                source['id'] = ids[source['id']]
                source['document_id'] = source['id']
                for note in item['concepts'].values():
                    for link in note.get('external_related', []):
                        link['version_id'] = ids.get(link['version_id'], link['version_id'])
                cloned[source['document_id']] = item
        with library(corpus, space, create=True) as store:
            folder = store.directory / 'releases' / release
            save(folder / 'bundle.json', cloned)
            records = materialize(cloned)
            BM25Index.build_documents(folder / 'index.sqlite', (
                (key, ' '.join(dict.fromkeys([r['title'], *r['terms']])), r['source']['title']+'\n'+r['text'])
                for key, r in records.items()), aliases={})
            with store.db:
                store.db.execute('INSERT INTO releases(id,created_at,bundle_hash,index_hash) VALUES (?,?,?,?)',
                    (release, 'frozen', digest(folder/'bundle.json'), digest(folder/'index.sqlite')))
        datasets.append({"space": space, "release": release, "synthetic": True,
                         "documents": len(cloned), "blocks": len(records)})
        releases[space] = release

    cases = []
    for name in ('evaluation-cases.json', 'evaluation-holdout.json'):
        for case in json.loads((PROJECT / 'retrieval' / name).read_text()):
            cases.append({'id': case['id'], 'space': 'rail-demo', 'question': case['question']})
    extra = ['单独使用席位', '儿童购票要身份证吗', '儿童可以单独乘车吗', '免费乘车儿童申明',
             '插件如何接入', 'GitLab 的项目地址', '工单来源', '项目资料授权', '管理插件', 'MCP',
             '审批和投递', 'qzxv9372layoutcheck']
    for i, question in enumerate(extra):
        cases.append({'id':f'document-{i}', 'space':'rail-demo','question':question})
    for i, question in enumerate(['单独使用席位','儿童购票要身份证吗','插件如何接入']):
        cases.append({'id':f'hops-{i}','space':'rail-demo','question':question,'candidate_k':1})
    for category in ['特殊旅客服务','默认分类','不存在的分类']:
        cases.append({'id':'scope-'+category,'space':'rail-demo','question':'单独使用席位','category':category})
    for i, question in enumerate(['Vega warranty','Warranty','备份','Disconnect power','Weight','qzxv9372layoutcheck']):
        cases.append({'id':f'format-{i}','space':'documents-demo','question':question})
    for space in ['scale-1000','scale-10000']:
        for i, question in enumerate(extra[:8]):
            cases.append({'id':f'{space}-{i}','space':space,'question':question})
    for case in cases:
        case['release_id'] = releases[case['space']]
    files = {str(p.relative_to(corpus)): digest(p) for p in corpus.glob('library/*/releases/*/*') if p.is_file()}
    save(directory/'manifest.json', {'datasets':datasets,'cases':cases,'files':files,
        'baseline_code':{str(p.relative_to(baseline)):digest(p) for p in baseline.rglob('*.py')}})
    print(json.dumps({'experiment':str(directory),'datasets':datasets,'cases':len(cases)},ensure_ascii=False))


def execute(code, corpus, case):
    sys.path.insert(0, str(code/'scripts'))
    sys.path.append(str(PROJECT/'runtime/retrieval-deps'))
    from kb_documents import library
    from kb_document_search import search_documents
    start = perf_counter()
    with library(corpus, case['space']) as store:
        result = search_documents(store, case['question'], **{k:v for k,v in case.items()
            if k not in {'id','space','question'}})
    return {'elapsed_ms':(perf_counter()-start)*1000,'result':canonical(result)}


def measure(directory, phase, repeats):
    output = directory / f'{phase}.json'
    if output.exists():
        raise ValueError('Measurement already exists')
    manifest = json.loads((directory/'manifest.json').read_text())
    corpus = directory/'corpus'
    for relative, expected in manifest['files'].items():
        if digest(corpus/relative) != expected:
            raise ValueError('Frozen corpus changed: '+relative)
    code = directory/'baseline' if phase == 'before' else PROJECT
    cold, warm = [], []
    for dataset in manifest['datasets']:
        cases = [c for c in manifest['cases'] if c['space'] == dataset['space']]
        worker = subprocess.run([sys.executable, str(Path(__file__).resolve()), 'worker', str(directory),
            '--phase',phase], input=json.dumps(cases[0]), capture_output=True, text=True, check=True,
            env={**os.environ, 'PYTHONPATH':str(PROJECT/'runtime/retrieval-deps')})
        cold.append({'space':dataset['space'], **json.loads(worker.stdout)})
        execute(code, corpus, cases[0])
        for case in cases:
            measurements = [execute(code,corpus,case) for _ in range(repeats)]
            assert all(m['result'] == measurements[0]['result'] for m in measurements)
            warm.append({'case':case,'elapsed_ms':[m['elapsed_ms'] for m in measurements],
                         'result':measurements[0]['result']})
        # Checkpoint completed datasets so long scaling runs remain inspectable.
        runtime = sys.modules.get('kb_document_runtime')
        save(directory/f'{phase}.progress.json', {'cold':cold,'warm':warm,
            'cache':runtime.DOCUMENT_CACHE.info() if runtime else None})
        print(f"{phase}: {dataset['space']} {len(cases)} cases", flush=True)
    save(output, {'phase':phase,'repeats':repeats,'cold':cold,'warm':warm})


def compare(directory):
    before=json.loads((directory/'before.json').read_text())
    after=json.loads((directory/'after.json').read_text())
    if [item['case'] for item in before['warm']] != [item['case'] for item in after['warm']]:
        raise ValueError('The compared question sets or parameters differ')
    rows, mismatches = [], []
    for old,new in zip(before['warm'],after['warm']):
        if old['case'] != new['case'] or old['result'] != new['result']:
            mismatches.append(old['case']['id'])
    manifest=json.loads((directory/'manifest.json').read_text())
    for relative, expected in manifest['files'].items():
        if digest(directory/'corpus'/relative) != expected:
            raise ValueError('Frozen publication changed: '+relative)
    for relative, expected in manifest['baseline_code'].items():
        if digest(directory/'baseline'/relative) != expected:
            raise ValueError('Frozen baseline implementation changed: '+relative)
    for dataset in manifest['datasets']:
        row={'space':dataset['space'],'blocks':dataset['blocks'],'synthetic':dataset['synthetic']}
        for label,data in [('before',before),('after',after)]:
            times=sorted(t for item in data['warm'] if item['case']['space']==dataset['space'] for t in item['elapsed_ms'])
            row[label]={'median_ms':round(statistics.median(times),3),'p95_ms':round(times[math.ceil(len(times)*.95)-1],3),
                'cold_ms':round(next(c['elapsed_ms'] for c in data['cold'] if c['space']==dataset['space']),3)}
        rows.append(row)
    result={'cases':len(before['warm']),'identical':len(before['warm'])-len(mismatches),
            'corpus_unchanged':True,'baseline_code_unchanged':True,'mismatches':mismatches,'timings':rows}
    save(directory/'comparison.json',result)
    save(directory/'after-code.json', {str(path.relative_to(PROJECT)):digest(path)
        for path in (PROJECT/'scripts').glob('*.py')})
    lines = ['# Frozen Document Search Comparison', '',
             f"Identical results and traces: {result['identical']}/{result['cases']}.", '',
             '| Space | Blocks | Before median ms | After median ms | Before P95 ms | After P95 ms |',
             '| --- | ---: | ---: | ---: | ---: | ---: |']
    for row in rows:
        lines.append(f"| {row['space']} | {row['blocks']} | {row['before']['median_ms']} | {row['after']['median_ms']} | {row['before']['p95_ms']} | {row['after']['p95_ms']} |")
    lines.extend(['', 'Scaling datasets duplicate frozen sources and do not represent semantic accuracy.',
                  'Cold process measurements and full raw results are in before.json and after.json.'])
    (directory/'comparison.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if mismatches:
        raise ValueError('Retrieval results changed; inspect the frozen experiment')


def visibility(directory, phase, repeats):
    """Benchmark authorized searches on synthetic chains, including both permission checks."""
    output = directory / f'visibility-{phase}.json'
    if output.exists() or repeats < 1:
        raise ValueError('Use a new experiment and a positive repeat count')
    code = directory / 'baseline' if phase == 'before' else PROJECT
    # 基线目录缺失时不能让 Python 回退到当前源码，造成两轮实际执行同一份实现。
    if not (code / 'scripts/kb_mcp_transport.py').is_file():
        raise ValueError('Missing frozen implementation')
    sys.path.insert(0, str(code / 'scripts'))
    from kb_access import AccessStore
    from kb_document_search import materialize
    from kb_documents import library
    from kb_mcp_transport import ToolService
    from kb_retrieval import BM25Index

    rows = []
    for depth in (1, 64, 512, 2048):
        # Document 0 is private; each successor depends on the previous version. One independent
        # document must still answer the query, so an empty result cannot pass this benchmark.
        documents = {}
        for number in range(depth + 2):
            key = str(number)
            links = [{'version_id': str(number - 1), 'block': 'a'}] if 0 < number <= depth else []
            text = 'Warranty ' + key
            documents[key] = {
                'source': dict(id=key, document_id=key, number=1, filename=key, title=text,
                               category='Support', tags=[], source_url=None,
                               digest=hashlib.sha256(text.encode()).hexdigest()),
                'blocks': {'a': dict(title=text, text=text, locator={'line': 1})}, 'run_id': key,
                'concepts': {'note': dict(title=text, boundary='', aliases=[], related=[],
                                          evidence=[dict(block='a', quote=text)], external_related=links)}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            access = AccessStore(root)
            access.create_principal('reader')
            access.create_principal('owner')
            access.grant_space('reader', 'chain')
            context = access.authenticate(access.issue('reader')['token'])
            with access.connect() as db:
                db.executemany("INSERT INTO document_access VALUES ('chain',?,'owner',?)",
                               ((key, 'private' if key == '0' else 'space') for key in documents))
            with library(root, 'chain', create=True) as store, store.db:
                store.db.executemany('INSERT INTO documents(id) VALUES (?)', ((k,) for k in documents))
                folder = store.directory / 'releases' / 'chain'
                save(folder / 'bundle.json', documents)
                BM25Index.build_documents(folder / 'index.sqlite',
                    ((k, r['title'], r['text']) for k, r in materialize(documents).items()), aliases={})
                store.db.execute("INSERT INTO releases(id,created_at,bundle_hash,index_hash) VALUES ('chain','fixed',?,?)",
                                 (digest(folder / 'bundle.json'), digest(folder / 'index.sqlite')))
            service = ToolService(access)
            result = canonical(service.search(context, 'chain', 'Warranty'))
            if [c['document_id'] for c in result['citations']] != [str(depth + 1)]:
                raise ValueError('Unexpected visibility')
            times = []
            for _ in range(repeats):
                start = perf_counter()
                actual = service.search(context, 'chain', 'Warranty')
                times.append((perf_counter() - start) * 1000)
                if canonical(actual) != result:
                    raise ValueError('Inconsistent results')
            rows.append(dict(depth=depth, elapsed_ms=times, result=result))
            print(depth, statistics.median(times), flush=True)
    save(output, rows)
    if phase == 'after':
        previous = json.loads((directory / 'visibility-before.json').read_text())
        if [(r['depth'], r['result']) for r in rows] != [(r['depth'], r['result']) for r in previous]:
            raise ValueError('Visibility results changed')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['freeze','measure','worker','compare','visibility'])
    parser.add_argument('directory',type=Path)
    parser.add_argument('--phase',choices=['before','after'],default='before')
    parser.add_argument('--repeats',type=int,default=3)
    args=parser.parse_args()
    directory=args.directory.resolve()
    if args.operation=='freeze': freeze(directory)
    elif args.operation=='measure': measure(directory,args.phase,args.repeats)
    elif args.operation=='compare': compare(directory)
    elif args.operation=='visibility': visibility(directory,args.phase,args.repeats)
    else:
        source=directory/'baseline' if args.phase=='before' else PROJECT
        print(json.dumps(execute(source,directory/'corpus',json.load(sys.stdin)),ensure_ascii=False))
