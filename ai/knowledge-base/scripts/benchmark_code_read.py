"""用本机源码副本验证 MCP 路由的逐行读取、搜索、配额和权限。"""

import hashlib
import json
import logging
import statistics
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi import FastAPI
from fastapi.testclient import TestClient
from benchmark_mcp_scope import lifespan


def run(root):
    from kb_access import AccessStore, bootstrap
    from kb_http_access import install_access
    from kb_mcp_transport import install_mcp
    from kb_sources import SourceService
    from benchmark_code_refresh import prepare

    admin = bootstrap(root)
    access = AccessStore(root)
    sources = SourceService(access)
    repo = root / "fixture"
    config, _ = prepare(sources, repo, "workspace", 0)
    config.update(id="fixture", project="fixture")
    (root / "config").mkdir()
    (root / "config/source-repositories.json").write_text(json.dumps({"sources": [config]}))
    # 单个合成长文件仅用于压到接近 2 MiB 上限，项目源码单列。
    (repo / "backend/large.js").write_text("let fixture = 0;\n" * 120000)
    sources.register(access.authenticate(admin["token"]), "fixture")
    version = sources.refresh(access.authenticate(admin["token"]), "fixture")["release_id"]
    access.create_principal("reader", roles=["developer"])
    access.grant_project("reader", "fixture", "read")
    headers = {"Authorization": "Bearer " + access.issue("reader")["token"], "Accept": "application/json, text/event-stream"}
    app = FastAPI(lifespan=lifespan)
    install_access(app, access)
    install_mcp(app, access)
    recall = next(repo.rglob("recall.py")).relative_to(repo).as_posix()
    cases = {
        "health": ("health", {}),
        "class": ("query_class", {"query": "TicketMapper"}),
        "table": ("query_table", {"query": "daily_train_seat"}),
        "route": ("find_endpoints", {"query": "seat-sell"}),
        "text": ("code_search", {"query": "ConfirmOrder Train"}),
        "head": ("code_read", {"path": recall}),
        "tail": ("code_read", {"path": recall, "line_start": 2880, "line_end": 2899}),
        "large": ("code_read", {"path": "backend/large.js", "line_start": 119981, "line_end": 120000}),
        "missing": ("code_read", {"path": "not-there.py"}),
    }
    with TestClient(app) as client:
        for name, (tool, args) in cases.items():
            times = []
            if tool != "health":
                args.update(source_id="fixture", release_id=version)
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": args}}
            for i in range(-2, 21):
                start = perf_counter()
                reply = client.post("/mcp", headers=headers, json=request).json()["result"]
                elapsed = (perf_counter() - start) * 1000
                value = reply["structuredContent"]
                assert not reply["isError"] and json.loads(reply["content"][0]["text"]) == value
                value["execution"].pop("elapsed_ms")
                if name in ("head", "tail", "large"):
                    assert len(value["data"]["lines"]) == (120 if name == "head" else 20)
                if name in ("class", "table", "route", "text"):
                    assert value["data"]["matches"]
                encoded = json.dumps(value, sort_keys=True).replace(version, "SNAPSHOT").encode()
                if i == -2:
                    expected = hashlib.sha256(encoded).hexdigest()
                assert hashlib.sha256(encoded).hexdigest() == expected
                if i >= 0:
                    times.append(elapsed)
            print(json.dumps(dict(case=name, ms=times, p50=statistics.median(times), digest=expected)), flush=True)


if __name__ == "__main__":
    logging.disable(logging.INFO)
    # 指定 knowledge-base 源码副本，不启动默认应用或连接开发库。
    sys.path.insert(0, str(Path(sys.argv[1]).resolve() / "scripts"))
    with TemporaryDirectory(prefix="xin-code-read-") as folder:
        run(Path(folder))
