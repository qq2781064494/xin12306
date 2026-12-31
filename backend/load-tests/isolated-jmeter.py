"""用项目 JMeter 计划向新建的本机临时网关发压，登录凭据只存于临时目录。"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import csv
from datetime import datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from jmeter_plan import order_input, samples, write_plan
from load_test_paths import JMETER_HOME, new_result_directory
from ticket_audit import reconcile

# 复用隔离栈的生命周期和会员登录，目标只能是脚本自己创建的网关。
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "scripts"))
from isolated_ticketing_smoke import JARS, LOOP, Member, Services, docker, require, wait

BUSINESS, MEMBER = "train12306_business", "train12306_member"


def issue(stack, folder, users, day, ticket, offset, burst, args):
    # 同步突发走普通入口；持续到达默认先入队，可用同一时钟对照普通受理路径。
    rates, rounds = ([], args.rounds) if burst else (args.rates, 1)
    seconds = args.seconds
    folder.mkdir(mode=0o700)
    port = urlsplit(stack.urls["gateway"]).port
    linux = args.runner == "linux"
    write_plan(folder, users, rounds, False, bool(rates) and not args.ordinary_rates, None, rates,
               host="host.docker.internal" if linux else LOOP, port=port)
    source = stack.private_file(folder.name + ".csv", "")
    passengers, keys = [], []
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        # 同步组每轮重新集合，沿用发压线程和连接，改用独立乘客与全新挑战。
        for step, rate in enumerate(rates or [0] * rounds, 1):
            for index in range(rate * seconds if rate else burst):
                # 会员循环使用，每笔独立乘客和验证码。只对本次新建的 Redis 预置测试挑战。
                user = users[index % len(users)]
                number = offset + len(keys) + 1
                body = order_input(day, ticket, number)
                passenger = body["tickets"][0]
                passengers.append(f"({int(passenger['passengerId'])},{int(user.subject)},"
                                  f"'{passenger['passengerName']}','{number:018d}','1')")
                keys.append(f"SET {body['imageCodeToken']} test EX 1800\r\n")
                timing = [step, round(((step - 1) * seconds + index / rate) * 1000)] if rate else []
                writer.writerow([user.token, json.dumps(body, ensure_ascii=False), 1 if rate else step, *timing])
    for start in range(0, len(keys), 1000):
        stack.sql("INSERT INTO train12306_member.passenger(id,member_id,name,id_card,type) VALUES "
                  + ",".join(passengers[start:start + 1000]) + ";")
    result = docker("exec", "-i", stack.redis_cid, "sh", "-c",
                    'REDISCLI_AUTH="$REDIS_PASSWORD" exec redis-cli -n 6 --pipe', data="".join(keys))
    require(f"errors: 0, replies: {len(keys)}" in result, "模拟挑战初始化失败")
    env = {k: os.environ[k] for k in ("LANG", "PATH", "JAVA_HOME", "LC_ALL") if k in os.environ}
    env.update(HEAP="-Xms128m -Xmx512m -Xss512k", JVM_ARGS="-XX:ActiveProcessorCount=4 -Dfile.encoding=UTF-8")
    jtl = folder / "samples.jtl"
    command = [str(JMETER_HOME / "bin/jmeter"), "-n", "-t", str(folder / "plan.jmx"),
               f"-Jthreads={burst or len(users)}", f"-Jinput={source}", "-Jhttpclient4.retrycount=0",
               "-l", str(jtl), "-j", str(folder / "jmeter.log"),
               "-Jjmeter.save.saveservice.output_format=xml", "-Jjmeter.save.saveservice.response_data=true"]
    if linux:
        # 仅把本次 CSV 和 JMeter 安装目录只读挂载，不能挂载包含服务配置的临时根目录。
        command = ["docker", "run", "--pull=never", "--rm", "--name", stack.label + "-jmeter",
                   "--network", stack.network, "--memory", "1536m", "--pids-limit", "2048",
                   "-v", f"{JMETER_HOME}:/jmeter:ro", "-v", f"{source}:{source}:ro",
                   "-v", f"{folder}:{folder}", "-w", str(folder), "-e", "HEAP", "-e", "JVM_ARGS",
                   "--entrypoint", "/bin/sh", "neo4j:5.26.0", "/jmeter/bin/jmeter", *command[1:]]
        # Docker CLI 沿用创建隔离栈时的本机上下文，容器只接收命令中列出的两项 JVM 设置。
        env = {**os.environ, **env}
    with (folder / "console.log").open("x") as log:
        try:
            subprocess.run(command, cwd=folder, env=env, check=True, stdout=log, stderr=subprocess.STDOUT,
                           timeout=150 + len(rates) * seconds)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            if linux:
                subprocess.run(["docker", "rm", "-f", stack.label + "-jmeter"], capture_output=True)
            raise
    source.unlink()
    return samples(jtl)


def percentiles(values):
    if not values:
        return None
    data = sorted(values)
    return [statistics.median(data), *(data[math.ceil(p * len(data)) - 1] for p in (.95, .99))]


def audit(stack, day, groups, expected, total, seats, ordinary_rates=False):
    def sql(database, query):
        require(database in (BUSINESS, MEMBER), "只允许查询本次隔离库")
        return stack.sql(f"USE {database}; {query};")

    # 普通响应按订单号对账，202 必须经受理回执找到同一会员的原单，不能把入队计作出票。
    rows = sql(BUSINESS, """
        SELECT o.id, IFNULL(q.request_id,'-'), CAST(UNIX_TIMESTAMP(t.sent_at)*1000 AS SIGNED)
        FROM confirm_order o JOIN ticket_outbox t ON t.order_id=o.id
        JOIN order_acceptance a ON a.order_id=o.id AND a.member_id=o.member_id
        LEFT JOIN queued_order_request q ON q.order_id=o.id AND q.member_id=o.member_id AND q.status='ACCEPTED'
        WHERE o.status='S' AND t.delivery_state='SENT' AND t.sent_at IS NOT NULL""")
    issued = {}
    for line in rows.splitlines():
        order, request, sent = line.split()
        key = ("accepted", order) if request == "-" else ("queued", request)
        issued[key] = (order, int(sent))
    ids, report, completions = [], {}, []
    for name, group in groups.items():
        times = []
        for sample in group:
            key = sample["category"], sample["id"]
            if key in issued:
                order, sent = issued.pop(key)
                ids.append(order)
                completions.append(sent)
                times.append(sent - sample["start"])
        start = min(r["start"] for r in group)
        elapsed = max(r["start"] + r["elapsed"] for r in group) - start
        end = start + elapsed
        report[name] = dict(count=len(group), categories=Counter(r["category"] for r in group),
                            window_ms=elapsed, rps=round(1000 * len(group) / max(elapsed, 1), 2),
                            first_ms=start, last_ms=end,
                            http_ms=percentiles([r["elapsed"] for r in group]),
                            issued=len(times), issued_ms=percentiles(times))
    # 以相邻档首请求划分不重叠的窗口，吞吐计入上一档积压的出票；时延按请求所属档计算。
    steps = sorted((g for k, g in report.items() if k.startswith("step")), key=lambda g: g["first_ms"])
    for i, group in enumerate(steps):
        begin = group["first_ms"]
        end = steps[i+1]["first_ms"] if i+1 < len(steps) else group["last_ms"]
        count = sum(begin <= t < end for t in completions)
        group["tickets_per_sec"] = round(1000 * count / max(end - begin, 1), 2)
        group["backlog"] = sum(r["start"] < end for rows in groups.values() for r in rows) - sum(t < end for t in completions)
    balances = sql(BUSINESS, f"SELECT shard_no,remaining FROM sk_token_shard WHERE date='{day}' AND train_code='G1001'")
    shards = dict(tuple(map(int, row.split())) for row in balances.splitlines())
    checks = reconcile(day, ids, sql, BUSINESS, MEMBER, shards)
    counts = stack.sql("""
        USE train12306_business;
        SELECT COUNT(*) FROM order_acceptance WHERE sent_at IS NOT NULL;
        SELECT COUNT(*) FROM train12306_member.ticket_receipt WHERE state='S';
        SELECT COUNT(DISTINCT t.passenger_id) FROM train12306_member.ticket t
            JOIN train12306_member.passenger p ON t.passenger_id=p.id AND t.member_id=p.member_id;
        SELECT COUNT(*) FROM queued_order_request;
        """)
    queued = {k for k in expected if k.startswith("step") and not ordinary_rates}
    checks.update(expected_samples={k: len(v) for k, v in groups.items()} == expected,
                  expected_routes=all(row["category"] == ("queued" if name in queued else "accepted")
                                      for name, group in groups.items() for row in group),
                  matched_all=not issued and len(ids) == total and len(shards) == 32,
                  receipts=list(map(int, counts.split())) == [total] * 3 + [sum(expected[k] for k in queued)],
                  stock=sql(BUSINESS, f"SELECT COUNT(*) FROM daily_train_ticket WHERE date='{day}' "
                                      f"AND train_code='G1001' AND edz={seats-total}") == "3")
    # 记录实际发出的负载形状；工作线程堵塞后追赶计划，均值仍可能看起来达标。
    arrivals = Counter((sample["start"] - steps[0]["first_ms"]) // 1000
                       for name, rows in groups.items() if name.startswith("step") for sample in rows)
    key = "ordinary_starts_per_second" if ordinary_rates else "queued_starts_per_second"
    return {"groups": report, "checks": checks, key: [arrivals[i] for i in range(max(arrivals, default=-1) + 1)]}


def burst_label(n, rounds, label):
    # 单轮标签兼容历史结果；多轮保留 JTL 中的轮号。
    return f"burst-{n}" if rounds == 1 else f"burst-{n}-{label}"


def run(args):
    require((JMETER_HOME / "bin/jmeter").is_file(), "未找到 JMETER_HOME/bin/jmeter")
    expected = {burst_label(n, args.rounds, f"round-{i+1}"): n for n in args.burst for i in range(args.rounds)}
    expected.update({f"step-{i}": r * args.seconds for i, r in enumerate(args.rates, 1)})
    total = sum(expected.values())
    require(0 < total <= 30000 and len(set(args.burst)) == len(args.burst), "请使用不同并发档，总量不超过三万")
    seats = math.ceil(total / 100) * 100
    out = new_result_directory("isolated-jmeter-" + secrets.token_hex(5))
    print(out.name, flush=True)
    with tempfile.TemporaryDirectory(prefix="xin-jmeter-") as root, ExitStack() as cleanup:
        stack = Services(Path(root), cleanup)
        stack.middleware()
        stack.prepare_queue()
        # 放大空库模板，每节 100 座，运行图、各区间库存和准入额度仍由正常日批生成。
        stack.sql("UPDATE train12306_business.train_carriage SET row_count=20,seat_count=100 WHERE train_code='G1001';")
        if seats > 100:
            values = [f"({910000000000000300+i},'G1001',{i},'2',100,20,5,NOW(3),NOW(3))"
                      for i in range(2, seats // 100 + 1)]
            stack.sql("INSERT INTO train12306_business.train_carriage VALUES " + ",".join(values) + ";")
        stack.reserve()
        stack.start_java(args.jar_dir, queued=True, poll_only=args.poll_only, ordinary_reserve=args.db_reserve,
                         seat_coalesce_ms=args.seat_coalesce_ms)
        wait(lambda: stack.healthy(JARS), "应用未就绪", 75)
        # 端口已能响应时日批仍可能在写大编组，必须等运行图事务全部提交。
        status = wait(lambda: stack.sql("SELECT status FROM train12306_business.timetable_batch_run "
                                       "WHERE status<>'RUNNING' ORDER BY started_at DESC LIMIT 1;"),
                      "未观测到 Business 自动日批", 120, interval=.5)
        require(status == "SUCCESS", "Business 自动日批未成功：" + status)
        http = cleanup.enter_context(httpx.Client(base_url=stack.urls["gateway"], timeout=30, trust_env=False))
        with ThreadPoolExecutor(max_workers=6) as pool:
            users = list(pool.map(lambda i: Member(http, f"199{i:08d}"), range(1, max(100, *args.burst)+1)))
        day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
        route = users[0].call("GET", "/business/daily-train-ticket/query-list?page=1&size=10"
                              f"&trainCode=G1001&start=北京&end=上海&date={day}")["list"][0]
        require(route["edz"] == seats, "初始库存不符")
        groups, sent = {}, 0
        for burst in args.burst + ([0] if args.rates else []):
            name = f"burst-{burst}" if burst else "steps"
            batch = issue(stack, out / name, users, day, route["id"], sent, burst, args)
            for label, rows in batch.items():
                groups[burst_label(burst, args.rounds, label) if burst else label] = rows
            sent += sum(map(len, batch.values()))
            print(name, sent, Counter(r["category"] for rows in batch.values() for r in rows), flush=True)
            # 突发之间排空；阶梯各档共享时钟连续发压，中间不清库存。
            deadline = time.monotonic() + 180
            target = sum(r["category"] in ("queued", "accepted") for g in groups.values() for r in g)
            while time.monotonic() < deadline:
                counts = stack.sql("USE train12306_business; SELECT COUNT(*) FROM ticket_outbox WHERE sent_at IS NOT NULL;"
                                   "SELECT COUNT(*) FROM order_acceptance WHERE sent_at IS NOT NULL;")
                if min(map(int, counts.split())) >= target:
                    break
                time.sleep(.5)
        result = audit(stack, day, groups, expected, total, seats, args.ordinary_rates)
        jars = [args.jar_dir / Path(v).name if args.jar_dir else BACKEND / v for v in JARS.values()]
        result.update(jars={j.name: hashlib.sha256(j.read_bytes()).hexdigest() for j in jars},
                      seats=seats, expected=expected, rates=args.rates, seconds=args.seconds,
                      runner=args.runner, rounds=args.rounds, poll_only=args.poll_only,
                      ordinary_rates=args.ordinary_rates, db_reserve=args.db_reserve, seat_coalesce_ms=args.seat_coalesce_ms)
        (out / "audit.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result), flush=True)
        failed = [key for key, ok in result["checks"].items() if not ok]
        if failed:
            raise RuntimeError(f"{out.name}/audit.json 未通过：{', '.join(failed)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar-dir", type=Path)
    parser.add_argument("--poll-only", action="store_true")
    parser.add_argument("--runner", choices=("host", "linux"), default="host")
    parser.add_argument("--burst", type=int, nargs="+", default=[20, 100])
    parser.add_argument("--rounds", type=int, choices=range(1, 101), default=1, metavar="1..100")
    parser.add_argument("--rates", type=int, nargs="*", default=[50, 100, 200], help="留空仅执行同步抢票")
    parser.add_argument("--ordinary-rates", action="store_true", help="阶梯压力改走普通订单入口")
    parser.add_argument("--db-reserve", type=int, choices=range(6), help="仅覆盖本次隔离栈的受理连接余量")
    parser.add_argument("--seat-coalesce-ms", type=int, choices=range(21), metavar="0..20", help="占座短批读取间隔")
    parser.add_argument("--seconds", type=int, default=10)
    args = parser.parse_args()
    require(all(1 <= n <= 500 for n in args.burst) and min(args.rates, default=1) > 0 and args.seconds > 0, "发压参数超出范围")
    run(args)
