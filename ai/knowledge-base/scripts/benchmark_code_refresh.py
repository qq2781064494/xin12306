"""在临时目录验证源码发布；只读取配置范围的源码，用临时本地 Git 仓库或独立工作区副本。"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import subprocess
import tempfile
from time import perf_counter
from unittest.mock import patch

from kb_access import AccessStore, bootstrap
import kb_sources


def prepare(service, repo, source, count):
    # 仅含被配置范围选中的文件，所有改动均在临时副本内。
    config = dict(kind="workspace", path=str(Path.cwd()), prefixes=["backend/", "frontend/", "ai/memo/"],
                  suffixes=[".java", ".xml", ".sql", ".vue", ".js", ".ts", ".py"])
    if source == "git":
        config["prefixes"] = [""]
        files = {f"T{i:05d}.java": f"package demo; class T{i} {{ int n() {{return {i};}} }}\n"
                 for i in range(count)}
        target = "T00000.java"
    else:
        files, _, _ = service.collect(config)
        target = next(name for name in files if name.endswith("/TrainService.java"))
    for name, body in files.items():
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body)

    def git(*args):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                        "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                       cwd=repo, check=True, capture_output=True)

    def change(i):
        if i and source == "git":
            (repo / target).write_text(f"package demo; class T0 {{ int n() {{return {i};}} }}\n")
        elif i:
            (repo / target).write_text(files[target] + f"\n// iteration {i}\n")
        if source != "workspace":
            git("add", "-f", ".")
            git("commit", "-m", f"fixture {i}")

    if source == "workspace":
        config["path"] = str(repo)
    else:
        git("init", "--initial-branch=main")
        change(0)
        config.pop("path")
        config.update(kind="git", url=repo.as_uri(), branch="main")
    return config, change


def inspect(service, row, release):
    # 排除发布时间与随机 ID，比较所有用户可见的索引字段和 FTS 排名。
    index = service.verify_snapshot(row, release) / "index.sqlite"
    h = hashlib.sha256()
    with closing(sqlite3.connect(index.as_uri()+"?mode=ro", uri=True)) as db:
        for query in ["path,text FROM files", "* FROM symbols", "* FROM endpoints", "* FROM tables_map",
                      "path,text FROM code_fts", "path,bm25(code_fts) FROM code_fts WHERE code_fts MATCH 'class OR train' ORDER BY 2"]:
            for record in db.execute("SELECT " + query):
                h.update(json.dumps(record, ensure_ascii=False).encode())
    return {"digest": h.hexdigest(), "index_bytes": index.stat().st_size}


def run(root, source, rounds, size):
    cfg = root / "config"
    cfg.mkdir()
    admin = bootstrap(root)
    access = AccessStore(root)
    service = kb_sources.SourceService(access)
    config, change = prepare(service, root / "demo", source, size)
    config.update(id="fixture", project="fixture")
    (cfg / "source-repositories.json").write_text(json.dumps({"sources": [config]}))
    ctx = access.authenticate(admin["token"])
    service.register(ctx, "fixture")
    # 注册会变更项目授权；和真实调用一样换用新身份快照。
    ctx = access.authenticate(admin["token"])
    row = service.source(ctx, "fixture", refresh=True)
    for i in range(rounds + 1):
        if i:
            change(i)
        for phase in (("initial",) if not i else ("modified", "unchanged")):
            calls = Counter()
            took = []
            def collect(config):
                start = perf_counter()
                result = kb_sources.SourceService.collect(service, config)
                took.append(perf_counter() - start)
                return result
            git = kb_sources.git
            def counted(*args, **kw):
                calls[args[0]] += 1
                return git(*args, **kw)
            with patch.object(service, "collect", collect), patch.object(kb_sources, "git", counted):
                start = perf_counter()
                result = service.refresh(ctx, "fixture")
                elapsed = perf_counter() - start
            assert result["state"] == ("no_change" if phase == "unchanged" else "published")
            release = result["release_id"]
            counts = service.manifest(row, release)["counts"]
            print(json.dumps(dict(i=i, phase=phase, seconds=elapsed, collect=sum(took), git=dict(calls),
                                  counts=counts, **inspect(service, row, release))), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=["git", "workspace", "project-git"])
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--files", type=int, default=1000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-src-") as temp:
        run(Path(temp), args.source, args.rounds, args.files)
