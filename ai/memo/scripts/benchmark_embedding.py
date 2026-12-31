"""本机回环验证 Memo 向量客户端；只用合成分块和固定响应，不连接模型和索引库。"""

import argparse
import asyncio
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import statistics
import sys
from threading import Thread
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_POST(self):
        assert self.path == "/v1/embeddings"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
        # 用分块序号标记合成向量，反序响应，确保批处理按 index 还原。
        data = [{"index": i, "embedding": [int(text[:6])] + [0.5] * 1023} for i, text in enumerate(texts)]
        payload = json.dumps({"model": "fixture", "data": data[::-1]}, separators=(",", ":")).encode()
        self.server.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


async def measure(args, server):
    # 在指定源码副本中导入业务逻辑，只加载仓库公开的测试配置。
    sys.path.insert(0, str(args.source.resolve()))
    os.environ["XIN_CONFIG_FILE"] = str(args.source.resolve().parents[1] / "config/fixtures/memo.yaml")
    os.environ["NO_PROXY"] = "127.0.0.1"
    from app.memo import vector_index as index

    settings = SimpleNamespace(base_url=f"http://127.0.0.1:{server.server_port}/v1", api_key="test-only",
                               model="requested", timeout_seconds=10, batch_size=args.batch)
    output = {}
    with patch.object(index, "get_embedding_client", return_value=settings), \
            patch.object(index, "get_milvus_index") as milvus, patch.object(index, "_upsert_keyword_documents") as keyword:
        for n in args.counts:
            event = SimpleNamespace(id=11, event_id="fixture", user_id="a", session_id="s",
                                    created_at=datetime(2031, 1, 1), event_type="user_message",
                                    content_text="".join(f"{i:06}".ljust(500, "段") for i in range(n)))
            times = []
            for sample in range(-1, args.repeat):
                server.calls = 0
                start = perf_counter()
                docs = index.build_vector_documents_for_event(event, "pending")
                await index.upsert_documents(docs)
                elapsed = (perf_counter() - start) * 1000
                actual, vectors = milvus.return_value.upsert_documents.call_args.args
                assert [v[0] for v in vectors] == [d.chunk_index for d in actual] == list(range(n))
                assert all(len(v) == 1024 for v in vectors)
                assert all(d.embedding_model == "fixture" for d in actual)
                keyword.assert_called_once_with(actual)
                milvus.reset_mock()
                keyword.reset_mock()
                if sample >= 0:
                    times.append(elapsed)
            print(n, server.calls, round(statistics.median(times), 3), flush=True)
            output[n] = dict(calls=server.calls, times_ms=times)
    with args.output.open("x") as f:
        json.dump(output, f)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--batch", type=int, default=1)
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--counts", type=int, nargs="+", default=[1, 16, 128])
    args = parser.parse_args()
    if args.output.exists():
        parser.error("请使用新输出路径")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            asyncio.run(measure(args, server))
        finally:
            server.shutdown()
