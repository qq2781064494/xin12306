"""在每次新建的隔离栈上，从网关提交到可查询出票成功。仅使用本地镜像和模拟车次。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
import secrets
import tempfile
import time
from zoneinfo import ZoneInfo

import httpx

from isolated_ticketing_smoke import JARS, Member, Services, docker, require, wait


def prepare(stack, user, route, index):
    # 每张票的乘客、验证码独立。夹具只取本次新容器刚生成的值，仍由正常业务端点消费。
    user.call("POST", "/member/passenger/save",
              dict(name=f"模拟乘客{index}", idCard=f"{index:018d}", type="1"))
    passenger = next(p for p in user.call("GET", "/member/passenger/query-mine") if p["name"] == f"模拟乘客{index}")
    key = secrets.token_hex(16)
    image = user.http.get("/business/kaptcha/image-code/" + key, headers={"token": user.token})
    require(image.status_code == 200 and image.content.startswith(b"\xff\xd8"), "隔离验证码生成失败")
    code = docker("exec", stack.redis_cid, "sh", "-c",
                  'REDISCLI_AUTH="$REDIS_PASSWORD" exec redis-cli --raw -n 6 GET "$1"', "challenge", key)
    require(len(code) == 4, "隔离验证码不存在")
    return dict(dailyTrainTicketId=route["id"], date=route["date"], trainCode="G1001", start="北京", end="上海",
                imageCodeToken=key, imageCode=code, lineNumber=0,
                tickets=[dict(passengerId=passenger["id"], passengerName=passenger["name"], seatTypeCode="2")])


def buy(user, order, queued):
    prefix = "/business/confirm-order/"
    started = time.perf_counter()
    if queued:
        reply = user.http.post(prefix + "requests", headers={"token": user.token}, json=order)
        require(reply.status_code == 202 and reply.json()["success"], "入队未确认")
        request_id = reply.json()["content"]["requestId"]
        order_id = None
    else:
        order_id = user.call("POST", prefix + "do", order)
    submitted = time.perf_counter()
    # 两版固定相同观察间隔，不能把浏览器轮询策略变动算成后端收益。
    while time.perf_counter() - started < 60:
        if order_id is None:
            result = user.call("GET", prefix + "requests/" + request_id)
            require(result["status"] in ("ACCEPTED", "PENDING_OR_UNKNOWN"), "受理被拒绝")
            order_id = result.get("orderId")
        if order_id is not None:
            state = user.call("GET", prefix + "query-line-count/" + str(order_id))
            if state == -1:
                return str(order_id), round((submitted-started)*1000, 2), round((time.perf_counter()-started)*1000, 2)
            require(state >= 0, "订单未出票")
        time.sleep(.02)
    raise TimeoutError("60 秒内未确认受理" if order_id is None else "60 秒内未确认出票")


def stages(stack, groups):
    # 同一 MySQL 的语句时间，避免混减 JVM 和宿主机时钟。仅首次领取成功才能倒推领取时间。
    rows = stack.sql("""
        USE train12306_business;
        SELECT o.id, TIMESTAMPDIFF(MICROSECOND,o.bench_at,t.bench_at),
               TIMESTAMPDIFF(MICROSECOND,t.bench_at,DATE_SUB(t.next_attempt,INTERVAL 30 SECOND)),
               TIMESTAMPDIFF(MICROSECOND,DATE_SUB(t.next_attempt,INTERVAL 30 SECOND),r.created_at),
               TIMESTAMPDIFF(MICROSECOND,r.created_at,t.sent_at)
        FROM confirm_order o JOIN ticket_outbox t ON t.order_id=o.id
             JOIN train12306_member.ticket_receipt r ON r.order_id=o.id
        WHERE o.status='S' AND t.delivery_state='SENT' AND t.attempts=1 AND r.state='S';
        """)
    timings = {}
    for line in rows.splitlines():
        key, *values = line.split()
        timings[key] = [int(v) // 1000 for v in values]
    require(len(timings) == sum(map(len, groups.values())), "存在重试或缺失回执，不能还原首次领取时间")
    return {name: [timings[key] for key in ids] for name, ids in groups.items()}


def run(jars, cold_topic, poll_only, *, trace=False, waves=1, queue_pull_ms=None):
    with tempfile.TemporaryDirectory(prefix="xin-orders-") as root, ExitStack() as cleanup:
        stack = Services(Path(root), cleanup)
        stack.middleware()
        if not cold_topic:
            stack.prepare_queue()
        print("中间件已就绪", flush=True)
        # 日批前只放大隔离车次的模板。座位、库存和令牌仍由实际服务生成。
        seats = max(100, 30 + 25 * waves)
        stack.sql(f"UPDATE train12306_business.train_carriage SET row_count={seats//5},seat_count={seats} WHERE train_code='G1001';")
        if trace:
            # 只对本次空夹具增加插入时间，业务语句、触发器与后续状态更新均不参与打点。
            for table in ("confirm_order", "ticket_outbox"):
                stack.sql(f"ALTER TABLE train12306_business.{table} ADD bench_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3);")
        stack.reserve()
        stack.start_java(jars, queued=True, poll_only=poll_only, queue_pull_ms=queue_pull_ms)
        wait(lambda: stack.healthy(JARS), "隔离 Java 未就绪", 75)
        print("应用已就绪", flush=True)
        http = cleanup.enter_context(httpx.Client(base_url=stack.urls["gateway"], timeout=30, trust_env=False))
        user = Member(http, "19900001101")
        day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
        def route():
            return user.call("GET", "/business/daily-train-ticket/query-list?page=1&size=10&trainCode=G1001"
                             + "&start=北京&end=上海&date=" + day)["list"][0]
        train = route()
        require(train["edz"] == seats, "模拟库存异常")
        results, seen, ids = {}, set(), {}
        for name, count, workers in [("warmup", 4, 1), ("serial", 24, 1)] + [("burst", 24, 12)] * waves:
            orders = [prepare(stack, user, train, len(seen) + i + 1) for i in range(count)]
            with ThreadPoolExecutor(max_workers=workers) as executor:
                jobs = [executor.submit(buy, user, o, i % 2 == 1) for i, o in enumerate(orders)]
                try:
                    rows = [job.result() for job in jobs]
                except Exception:
                    stack.diagnostic()
                    print(stack.sql("""
                        USE train12306_business;
                        SELECT status,COUNT(*) FROM confirm_order GROUP BY status;
                        SELECT status,COUNT(*) FROM queued_order_request GROUP BY status;
                        SELECT delivery_state,attempts,COUNT(*) FROM ticket_outbox GROUP BY delivery_state,attempts;
                        SELECT attempts,COUNT(*) FROM order_retry GROUP BY attempts;
                        """), flush=True)
                    raise
            seen.update(row[0] for row in rows)
            results.setdefault(name, []).extend(row[1:] for row in rows)
            ids.setdefault(name, []).extend(row[0] for row in rows)
            print(name, len(seen), flush=True)
        total = sum(map(len, results.values()))
        require(len(seen) == total and route()["edz"] == seats - total, "订单去重或库存不符")
        tickets = user.call("GET", "/member/ticket/query-list?page=1&size=10")
        require(tickets["total"] == total, "会员车票数量不符")
        audit = stack.sql("""
            SELECT COUNT(*),COUNT(DISTINCT passenger_id),COUNT(DISTINCT seat_row,seat_col)
              FROM train12306_member.ticket;
            SELECT COUNT(*) FROM train12306_member.ticket_receipt WHERE state='S';
            SELECT COUNT(*) FROM train12306_business.ticket_outbox WHERE delivery_state='SENT';
            SELECT COUNT(*) FROM train12306_business.queued_order_request WHERE status='ACCEPTED';
            """)
        require(list(map(int, audit.split())) == [total]*5+[total//2], "座位、乘客或回执不符")
        if trace:
            results["stages"] = stages(stack, ids)
        print(json.dumps(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar-dir", type=Path, help="独立构建的四个应用包所在目录")
    parser.add_argument("--cold-topic", action="store_true", help="保持旧版在首单到达时才创建主题的时序")
    parser.add_argument("--poll-only", action="store_true", help="关闭两处提交唤醒，恢复原有后台扫描时序")
    parser.add_argument("--stages", action="store_true", help="仅在隔离空库采集四段 SQL 时间差")
    parser.add_argument("--waves", type=int, default=1, choices=range(1, 9), help="每波重新准备 24 笔独立订单")
    parser.add_argument("--queue-pull-ms", type=int, choices=(0, 10, 30, 60), help="隔离 Broker 消费拉取间隔")
    args = parser.parse_args()
    run(args.jar_dir.resolve() if args.jar_dir else None, args.cold_topic, args.poll_only,
        trace=args.stages, waves=args.waves, queue_pull_ms=args.queue_pull_ms)
