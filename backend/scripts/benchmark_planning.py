"""用真实网关、MySQL、票务 MCP 和独立 Worker 计时；不调用模型或下单。"""

import argparse
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from zoneinfo import ZoneInfo

import httpx

from isolated_ticketing_smoke import Member, isolated, require, verify_api


class TimedMember(Member):
    def call(self, method, path, *args, **kwargs):
        started = perf_counter()
        result = super().call(method, path, *args, **kwargs)
        # 从第二份委托和第二个签名发出算起，以客户端首次看到相应状态为止。
        if path.endswith("/me/mandate"):
            self.times["mandate"] = started
        elif path.endswith("/decisions"):
            self.times["signed"] = started
        elif method == "GET" and path.startswith("/agent-api/trips/") and result:
            scope = result["scopes"][0]
            for stage in ("pending", "active"):
                if scope[stage]:
                    self.times.setdefault(stage, perf_counter())
        return result


def run(jars):
    # 与正式模板同为 5 秒，25 ms 观察间隔仅用于计时，不更改 Worker 重试与续租周期。
    with isolated(jars=jars, poll_seconds=5) as stack, httpx.Client(
            base_url=stack.urls["gateway"], timeout=60, trust_env=False) as http:
        group = [(TimedMember(http, "19900001101"), "北京"), (TimedMember(http, "19900001102"), "天津")]
        day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
        print("round draft_ms verify_ms total_ms")
        for i in range(7):
            times = {}
            for member, _ in group:
                member.times = times
            started = perf_counter()
            verify_api(group, day, interval=.025)
            durations = (times["pending"] - times["mandate"], times["active"] - times["signed"],
                         perf_counter() - started)
            print(i, *(round(v * 1000, 2) for v in durations), flush=True)
        require(stack.sql("SELECT COUNT(*) FROM train12306_business.confirm_order") == "0", "规划产生了订单")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar-dir", type=Path, help="可选的独立构建目录")
    folder = parser.parse_args().jar_dir
    run(folder.resolve() if folder else None)
