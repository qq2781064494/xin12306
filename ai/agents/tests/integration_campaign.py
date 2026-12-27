"""同一个 25 天任务：独立 HTTP API、双 Worker、真实进程重启和临时数据库，模型与票务均模拟。"""

import argparse
import asyncio
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
import json
import multiprocessing as mp
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import time

import httpx
import jwt
import sqlalchemy as sa
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from travel.__main__ import migrate
from travel.api import create_app
from travel.common import epoch, iso, uid
from travel.mcp_clients import ToolError
from travel.storage import Store, events, inbox, jobs
from integration_recovery import Child, LEASE, count, temporary_mysql


class Failure(Exception):
    """只接受脚本内固定的阶段标签，绝不包含请求正文或底层数据库异常。"""


def check(ok, tag):
    if not ok:
        raise Failure(tag)


@dataclass
class Clock:
    """跨进程共享的实验时钟和故障开关；不改业务表的 due、until 或订单事实。"""
    now: object
    searches: object
    outage: object

    def __call__(self):
        return self.now.value


class Tickets:
    def __init__(self, clock):
        self.clock = clock

    async def search(self, token, *, date, start, end, seat_type, transfer, train_code=None):
        with self.clock.searches.get_lock():
            self.clock.searches.value += 1
        if self.clock.outage.value:
            raise ToolError("UNAVAILABLE")
        opening = epoch(date + "T00:15:00+08:00") - 14 * 86400
        if self.clock() < opening:
            return dict(options=[], coverage="OUTSIDE_WINDOW", truncated=False,
                        observed_at=iso(self.clock()), next_check=iso(opening))
        # 库存仅作可重复的外部事实替身，未替换正式规划、承诺、签字或事务逻辑。
        routes = {"北京南": ("G1", "06:30", "11:24"), "杭州东": ("G7572", "09:58", "11:05"),
                  "嘉兴南": ("G7572", "10:31", "11:05"), "上海虹桥": ("G7371", "08:10", "09:00")}
        train, depart, arrive = routes[start]
        leg = dict(train=train, run_date=date, start=start, end=end, seat=seat_type, price=10000, stock=5,
                   departure=f"{date}T{depart}:00+08:00", arrival=f"{date}T{arrive}:00+08:00")
        options = [{"legs": [leg]}] if not train_code or train_code == train else []
        return dict(options=options, coverage="SIMULATED", truncated=False, observed_at=iso(self.clock()))


def _api(pipe, url, clock, secret):
    store = Store(url, clock=clock, lease_seconds=LEASE)

    async def serve():
        app = create_app(store, Tickets(clock), None, secret, simulated=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False,
                                                   timeout_graceful_shutdown=2))
            server.capture_signals = nullcontext
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        check(not task.done(), "API_START")
                        await asyncio.sleep(.01)
                pipe.send(("ready", sock.getsockname()[1]))
                check(await asyncio.to_thread(pipe.recv) == "stop", "API_STOP")
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 5)

    try:
        asyncio.run(serve())
    finally:
        store.engine.dispose()
        pipe.close()


class Api:
    def __init__(self, stack, url, clock, secret):
        ctx = mp.get_context("spawn")
        self.pipe, other = ctx.Pipe()
        self.process = ctx.Process(target=_api, args=(other, url, clock, secret))
        self.process.start()
        other.close()
        stack.callback(self.stop)
        check(self.pipe.poll(20), "API_START_TIMEOUT")
        state, port = self.pipe.recv()
        check(state == "ready", "API_START")
        self.base = f"http://127.0.0.1:{port}/agent-api"
        self.secret = secret

    def request(self, who, path, body=None, *, operation=None, expected=200):
        now = int(time.time())
        token = jwt.encode(dict(sub=who, aud="xin12306-agent", iat=now, exp=now + 45),
                           self.secret, algorithm="HS256")
        headers = {"X-Agent-Assertion": token, "X-Operation-Id": operation or uid()}
        method = "GET" if body is None else "PUT" if path.endswith("/mandate") else "POST"
        # 每次新建短连接，API 重启后不能靠原进程内存或旧连接恢复。
        with httpx.Client(trust_env=False, timeout=10) as http:
            response = http.request(method, self.base + path, headers=headers, json=body)
        check(response.status_code == expected, f"HTTP_{response.status_code}_EXPECTED_{expected}")
        check(response.headers.get("Cache-Control") == "no-store", "CACHE_POLICY")
        return response.json()

    def stop(self):
        if self.process.is_alive():
            try:
                self.pipe.send("stop")
            except (BrokenPipeError, OSError):
                pass
            self.process.join(3)
        if self.process.is_alive():
            self.process.kill()
        self.process.join(5)
        self.pipe.close()


def drain(store, children):
    for _ in range(4):
        for child in children:
            child.pipe.send(("drain", 40))
        for child in children:
            child.receive()
        with store.transaction() as tx:
            if not count(tx, jobs, sa.or_(jobs.c.owner.is_not(None), jobs.c.due <= tx.now)):
                return
    raise AssertionError("WORK_BUDGET")


def exercise(url, report):
    ctx = mp.get_context("spawn")
    start = epoch("2031-03-01T10:00:00+08:00")
    clock = Clock(ctx.Value("q", start), ctx.Value("q", 0), ctx.Value("b", False))
    with ExitStack() as stack:
        store = Store(url, clock=clock, lease_seconds=LEASE)
        stack.callback(store.engine.dispose)
        migrate(store)
        secret = secrets.token_urlsafe(48)
        api = Api(stack, url, clock, secret)
        workers = [Child(stack, url, clock, Tickets), Child(stack, url, clock, Tickets)]
        pids = {api.process.pid, *(w.process.pid for w in workers)}
        report["stage"] = "setup"
        created = api.request("101", "/trips", dict(title="长期同行", alias="甲", date="2031-03-22",
                              destination="上海虹桥", latest="14:00", max_gap=30))
        path, sid = "/trips/" + created["trip_id"], created["scope_id"]
        for who, alias in (("102", "乙"), ("103", "丙")):
            invite = api.request("101", path + "/invitations", {})
            api.request(who, "/invitations/" + invite["invitation_id"] + "/accept", {"alias": alias})
        trip = api.request("102", path)
        participants = trip["scopes"][0]["participants"]
        back = api.request("101", path + "/scopes", dict(title="返程", date="2031-03-26", latest="14:00",
            destination="杭州东", max_gap=30, same_train=True, participants=participants[1:]))["scope_id"]
        bodies = {}
        for who, station in (("101", "北京南"), ("102", "杭州东"), ("103", "嘉兴南")):
            body = dict(scope_id=sid, revision=0, start=station, share=True, solo_wait=15 if who == "102" else 30)
            api.request(who, path + "/me/mandate", body)
            bodies[who] = body
        for who in ("102", "103"):
            api.request(who, path + "/me/mandate", dict(scope_id=back, revision=0, start="上海虹桥", share=True))

        def scope(which=sid):
            return next(s for s in api.request("102", path)["scopes"] if s["id"] == which)

        def observe(stage):
            shared = api.request("102", path)
            report["checkpoints"].append(dict(stage=stage, at=iso(clock()), status=shared["status"],
                scopes=[dict(status=s["status"], version=(s["active"] or {}).get("version"),
                             pending=(s["pending"] or {}).get("version")) for s in shared["scopes"]]))

        drain(store, workers)
        check(all(s["pending"] is None for s in api.request("102", path)["scopes"]), "WINDOW_BYPASS")
        observe("waiting_window")
        # 在外部结果已经返回、尚未提交时真正杀掉 Worker，以同一工作号接管。
        report["stage"] = "takeover"
        clock.now.value = start + 7 * 86400
        held, _ = workers[0].call("hold_search")
        workers[0].process.kill()
        workers[0].process.join(5)
        check(workers[0].process.exitcode < 0, "NO_CRASH")
        clock.now.value += LEASE + 1
        takeover = workers[1].call("claim")
        check(takeover and takeover.id == held.id and takeover.epoch == held.epoch + 1, "TAKEOVER")
        check(workers[1].call("process", takeover), "TAKEOVER_COMMIT")
        workers[0] = Child(stack, url, clock, Tickets)
        pids.add(workers[0].process.pid)
        check(not workers[0].call("process", held), "STALE_COMMIT")
        drain(store, workers)
        mine = api.request("103", path + "/me")
        request = next(c for c in mine["commitments"] if c["status"] == "PENDING")
        check(scope()["pending"] is None, "UNCONFIRMED_PLAN")
        api.request("103", "/commitments/" + request["id"] + "/responses", {"accept": True})
        drain(store, workers)
        plan = scope()["pending"]
        check(plan and plan["gap"] == 19, "FIRST_PLAN")
        observe("waiting_signatures")
        decision = dict(digest=plan["digest"], decision="CONFIRM")
        decision_path, operation = "/proposals/" + plan["id"] + "/decisions", uid()
        first_reply = api.request("101", decision_path, decision, operation=operation)
        # 收据在数据库；HTTP API 进程崩溃后重放同一点击，不能丢失或复制签名。
        report["stage"] = "api_restart"
        api.process.kill()
        api.process.join(5)
        api = Api(stack, url, clock, secret)
        pids.add(api.process.pid)
        check(api.request("101", decision_path, decision, operation=operation) == first_reply, "RECEIPT_REPLAY")
        for who in ("102", "103"):
            api.request(who, decision_path, decision)
        clock.outage.value = True
        drain(store, workers)
        current = scope()
        check(current["active"] is None and len(current["pending"]["confirmed"]) == 3, "LOST_SIGNATURES")
        observe("verification_outage")
        clock.outage.value = False
        clock.now.value += 5
        drain(store, workers)
        check(scope()["active"]["id"] == plan["id"], "RECOVER_VERIFICATION")
        observe("outbound_agreed")

        report["stage"] = "withdrawal"
        clock.now.value = start + 11 * 86400
        drain(store, workers)
        return_plan = scope(back)["pending"]
        check(return_plan and return_plan["gap"] == 0, "RETURN_WINDOW")
        api.request("103", "/commitments/" + request["id"] + "/withdraw", {})
        drain(store, workers)
        check(scope()["blocked"] and scope()["pending"] is None, "WITHDRAWAL_BYPASS")
        check(scope(back)["pending"] == return_plan, "UNRELATED_RETURN_CHANGED")
        observe("waiting_personal_change")
        # 仅本人明确接受多等四分钟；不能把此前全组签字或他人撤回视为放宽授权。
        api.request("102", path + "/me/mandate", dict(bodies["102"], revision=1, solo_wait=19))
        drain(store, workers)
        revised = scope()["pending"]
        check(revised and revised["id"] != plan["id"] and not revised["confirmed"], "REUSED_SIGNATURE")
        # 已生效旧版的重复确认是幂等回执；关键是不向新的待签版本继承任何签名。
        api.request("101", decision_path, decision)
        check(scope()["pending"]["id"] == revised["id"] and not scope()["pending"]["confirmed"],
              "OLD_ACK_CHANGED_NEW_PLAN")
        for who in ("101", "102", "103"):
            api.request(who, "/proposals/" + revised["id"] + "/decisions",
                        dict(digest=revised["digest"], decision="CONFIRM"))
        for who in ("102", "103"):
            api.request(who, "/proposals/" + return_plan["id"] + "/decisions",
                        dict(digest=return_plan["digest"], decision="CONFIRM"))
        drain(store, workers)
        check(scope()["active"]["id"] == revised["id"] and scope(back)["active"]["id"] == return_plan["id"], "REPLAN")
        check(len(api.request("101", path)["scopes"]) == 1, "PRIVATE_RETURN")
        check("返程" not in str(api.request("101", path + "/events")), "EVENT_LEAK")
        observe("both_scopes_agreed")

        report["stage"] = "completion"
        for offset, actors, which in ((21, ("101", "102", "103"), sid), (25, ("102", "103"), back)):
            clock.now.value = start + offset * 86400 + 2 * 3600
            drain(store, workers)
            for who in actors:
                api.request(who, "/scopes/" + which + "/complete", {})
            observe("outbound_completed" if which == sid else "return_completed")
        check(api.request("102", path)["status"] == "COMPLETED", "INCOMPLETE_TASK")
        with store.transaction() as tx:
            trip = tx.load(created["trip_id"])
            records = tx.conn.execute(sa.select(events.c.seq, events.c.audience).where(events.c.trip == trip["id"])).all()
            deliveries = set(tx.conn.execute(sa.select(inbox.c.seq, inbox.c.member).where(inbox.c.trip == trip["id"])).all())
            check(deliveries == {(seq, person) for seq, audience in records for person in audience}, "NOTIFICATION_SET")
            check(len(records) == trip["seq"], "EVENT_SEQUENCE")
            runs = [r for s in trip["scopes"].values() for r in s.get("runs", [])]
            check(all(r["model_calls"] == 0 and r["mcp_calls"] == 0 for r in runs), "UNEXPECTED_EXTERNAL_CALL")
            report.update(events=len(records), notifications=len(deliveries))
        report.update(passed=True, stage="complete", elapsed_days=(clock() - start) / 86400,
                      api_restarts=1, worker_crashes=1, independent_processes=len(pids),
                      lease_epochs=[held.epoch, takeover.epoch], simulated_searches=clock.searches.value,
                      stale_commits=0, duplicate_signatures=0, privacy_leaks=0, final_status="COMPLETED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("sqlite", "mysql"), default="sqlite")
    parser.add_argument("--mysqld", default="mysqld")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(mode="SIMULATED", model_calls=0, mcp_calls=0, stage="setup", passed=False, checkpoints=[])
    # 先保留文件名，失败也落盘；只记录固定阶段和异常类型，不记录凭据、私人资料或 HTTP 正文。
    root = None
    with args.output.open("x", encoding="utf-8") as stream:
        try:
            with tempfile.TemporaryDirectory(prefix="xin-campaign-", dir="/tmp") as folder:
                root = Path(folder).resolve()
                if args.engine == "mysql":
                    with temporary_mysql(root, args.mysqld) as (url, version):
                        report["database"] = "MySQL " + version
                        exercise(url, report)
                else:
                    report["database"] = "SQLite"
                    exercise(sa.URL.create("sqlite", database=str(root / "campaign.db")), report)
            report["cleaned"] = not root.exists()
        except Exception as exc:
            report.update(error=type(exc).__name__, passed=False)
            if isinstance(exc, Failure):
                report["failure_tag"] = str(exc)
        finally:
            if root is not None:
                report["cleaned"] = not root.exists()
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(report, ensure_ascii=False))
    if not report["passed"] or not report.get("cleaned"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
