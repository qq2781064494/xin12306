"""在临时网关用同一张座位表对照用户销售图和管理列表。仅保存合成座位的 JTL。"""

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import csv
import hashlib
import json
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import httpx

from jmeter_plan import write_plan
from load_test_paths import JMETER_HOME, new_result_directory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from isolated_ticketing_smoke import JARS, LOOP, Member, Services, require, wait

THREADS, WARM, ROUNDS = 20, 12, 40
PATHS = {
    "sale": "/business/seat-sell/query?date=2031-01-01&trainCode=BENCH",
    "admin": "/business/admin/daily-train-seat/query-list?page=2&size=100&trainCode=BENCH",
}


def plan(out, users, port):
    # 保留项目的 CSV、令牌头、每轮集合点和连接复用；用 GET 替换提交，不携带订单体。
    write_plan(out, users, len(PATHS) * (WARM + ROUNDS), False, False, None, [], host=LOOP, port=port)
    file = out / "plan.jmx"
    xml = ET.parse(file)
    sampler = xml.find(".//HTTPSamplerProxy")
    sampler.find(".//collectionProp").clear()
    sampler.find(".//collectionProp").set("name", "Arguments.arguments")
    for name, value in [("postBodyRaw", "false"), ("method", "GET"), ("path", "${payload}")]:
        sampler.find(f'./*[@name="HTTPSampler.{name}"]').text = value
    xml.find(".//TestPlan").set("testname", "隔离网关：销售图和管理列表")
    xml.find(".//ThreadGroup").set("testname", "同步读取同一车次")
    xml.write(file, encoding="UTF-8", xml_declaration=True)


def audit(file, expected):
    counts, times = Counter(), defaultdict(list)
    first, last = None, 0
    for _, row in ET.iterparse(file, events=("end",)):
        if row.tag != "httpSample":
            continue
        label = row.get("lb").removeprefix("round-")
        name, number = label.split("-")
        counts[label] += 1
        body = row.findtext("responseData", "").encode()
        require(row.get("s") == "true" and row.get("rc") == "200" and body == expected[name],
                "响应状态或完整 JSON 不一致：" + label)
        if int(number) >= WARM:
            start, elapsed = int(row.get("ts")), int(row.get("t"))
            times[name].append(elapsed)
            first = start if first is None else min(start, first)
            last = max(last, start + elapsed)
        row.clear()
    require(counts == {f"{name}-{i}": THREADS for name in PATHS for i in range(WARM + ROUNDS)}, "样本数量异常")
    result = {name: dict(samples=len(values), p50_ms=statistics.median(values),
                         p95_ms=sorted(values)[len(values) * 95 // 100 - 1],
                         sha256=hashlib.sha256(expected[name]).hexdigest()) for name, values in times.items()}
    # 两个接口共用一个时间窗；包含同步组集合点的等待，不相加各接口的瞬时吞吐。
    result["requests_per_second"] = round(sum(map(len, times.values())) * 1000 / (last - first), 1)
    return result


def run(jars):
    out = new_result_directory("isolated-display-" + secrets.token_hex(5))
    print(out.name, flush=True)
    with tempfile.TemporaryDirectory(prefix="xin-reads-") as root, ExitStack() as cleanup:
        stack = Services(Path(root), cleanup)
        stack.middleware()
        stack.reserve()
        stack.start_java(jars)
        wait(lambda: stack.healthy(JARS), "应用未就绪", 75)
        status = wait(lambda: stack.sql("SELECT status FROM train12306_business.timetable_batch_run "
                                       "WHERE status<>'RUNNING' ORDER BY started_at DESC LIMIT 1;"), "日批未结束", 90)
        require(status == "SUCCESS", "日批未成功")
        # 固定 ID、日期和位图使不同构建的响应也可以逐字节核对。
        rows = [f"({id_ + 910000000000000000},'2031-01-01','BENCH',{id_ // 100 + 1},"
                f"'{id_ % 100 // 5 + 1:02d}','{'ABCDF'[id_ % 5]}','2',{id_ % 100 + 1},'{id_ % 16:04b}',NULL,NULL)"
                for id_ in range(1200)]
        stack.sql("INSERT INTO train12306_business.daily_train_seat VALUES " + ",".join(rows) + ";")
        url = stack.urls["gateway"]
        http = cleanup.enter_context(httpx.Client(base_url=url, timeout=30, trust_env=False))
        users = [Member(http, f"1990000{i:04d}") for i in range(1101, 1101 + THREADS)]
        expected = {}
        for name, path in PATHS.items():
            response = http.get(path, headers={"token": users[0].token})
            data = response.json()
            require(response.status_code == 200 and data["success"], name + " 单次读取失败")
            page = data["content"]
            if name == "admin":
                require(page["total"] == 1200 and len(page["list"]) == 100
                        and all(s["carriageIndex"] == 2 for s in page["list"]), "第二页不正确")
            else:
                require(len(page) == 1200 and all(s["sell"] == f"{i % 16:04b}" for i, s in enumerate(page)),
                        "座位顺序或位图错误")
            expected[name] = response.content
        plan(out, users, urlsplit(url).port)
        source = stack.private_file("display.csv", "")
        with source.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            for i in range(WARM + ROUNDS):
                for name, path in PATHS.items():
                    writer.writerows((user.token, path, f"{name}-{i}") for user in users)
        jtl = out / "samples.jtl"
        env = {k: os.environ[k] for k in ("PATH", "JAVA_HOME", "LANG", "LC_ALL") if k in os.environ}
        with (out / "console.log").open("x") as log:
            subprocess.run([str(JMETER_HOME / "bin/jmeter"), "-n", "-t", "plan.jmx", "-l", jtl.name,
                            "-j", "jmeter.log", f"-Jinput={source}", f"-Jthreads={THREADS}", "-Jhttpclient4.retrycount=0",
                            "-Jjmeter.save.saveservice.output_format=xml", "-Jjmeter.save.saveservice.response_data=true"],
                           env=env, cwd=out, check=True, timeout=180, stdout=log, stderr=subprocess.STDOUT)
        result = audit(jtl, expected)
        (out / "audit.json").write_text(json.dumps(result, indent=2) + "\n")
        print(result, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar-dir", type=Path, help="传入四个独立服务包所在目录；默认使用各模块的构建产物")
    run(parser.parse_args().jar_dir)
