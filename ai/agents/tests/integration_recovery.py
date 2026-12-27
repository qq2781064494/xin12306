"""独立进程回放。只接受全新私有 Unix socket 的 mysqld 或临时 SQLite，不接受已有库地址。"""

import argparse
import asyncio
import json
import multiprocessing as mp
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, ExitStack

import pymysql
import sqlalchemy as sa

# 直接运行 tests/ 下的脚本以及 spawn 重载时均使用同一份项目代码。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from travel import commands
from travel.__main__ import migrate
from travel.common import iso, Problem
from travel.storage import Store, events, inbox, jobs, receipts, trips
from travel.worker import Worker


LEASE = 4
CRASH_MARKER = "中断前尚未提交的通知"


def check(ok, message):
    if not ok:
        raise AssertionError(message)


@contextmanager
def temporary_mysql(root, executable):
    """禁用配置文件、TCP 和现有路径；初始化后先确认进程与目录，再做任何 DDL。"""
    found = shutil.which(executable)
    if not found:
        raise RuntimeError("未找到 mysqld，请指定 --mysqld，或单独运行 --engine sqlite")
    binary = Path(found).resolve()
    data, sock, pid = root / "data", root / "db.sock", root / "db.pid"
    args = [str(binary), "--no-defaults", "--skip-networking", "--loose-mysqlx=OFF",
            f"--basedir={binary.parent.parent}", f"--datadir={data}", f"--tmpdir={root}",
            f"--pid-file={pid}", f"--socket={sock}", "--secure-file-priv=NULL",
            "--local-infile=0", "--performance-schema=OFF", "--innodb-buffer-pool-size=32M",
            "--innodb-log-file-size=8M", "--character-set-server=utf8mb4"]
    with (root / "mysql.log").open("w+b") as log:
        opts = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    env={"PATH": os.defpath, "LC_ALL": "C"})
        subprocess.run([*args, "--initialize-insecure"], check=True, timeout=45, **opts)
        server = subprocess.Popen(args, **opts)
        try:
            deadline = time.monotonic() + 30
            while server.poll() is None and time.monotonic() < deadline:
                if sock.is_socket():
                    try:
                        admin = pymysql.connect(user="root", unix_socket=str(sock), connect_timeout=2,
                                                read_timeout=3, autocommit=True)
                        break
                    except pymysql.OperationalError:
                        pass
                time.sleep(0.1)
            else:
                # 仅显示本实例创建用户之前的启动错误；从未读取现有 MySQL 服务日志。
                log.seek(0)
                failures = [line.decode(errors="replace").strip() for line in log if b"[ERROR]" in line]
                raise RuntimeError("临时 mysqld 未在专属 Unix socket 就绪: " + "; ".join(failures[-3:]))
            password = secrets.token_urlsafe(32)
            with admin, admin.cursor() as cur:
                cur.execute("SELECT VERSION(), @@datadir, @@socket, @@skip_networking")
                version, home, socket_path, no_tcp = cur.fetchone()
                check(no_tcp and data.samefile(home) and sock.samefile(socket_path)
                      and int(pid.read_text()) == server.pid, "实例身份不符，拒绝操作")
                cur.execute("CREATE DATABASE recovery CHARACTER SET utf8mb4")
                cur.execute("CREATE USER 'agent'@'localhost' IDENTIFIED BY %s", (password,))
                cur.execute("GRANT CREATE, ALTER, INDEX, SELECT, INSERT, UPDATE, DELETE "
                            "ON recovery.* TO 'agent'@'localhost'")
            # 随机凭据只由父进程通过进程间管道传输，不在 argv、日志和服务配置中出现。
            url = sa.URL.create("mysql+pymysql", username="agent", password=password, database="recovery",
                                query={"unix_socket": str(sock), "charset": "utf8mb4", "connect_timeout": "3"})
            yield url, version
        finally:
            # 只停止本脚本创建的子进程，不按名称或端口查找/停止任何既有服务。
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


class Timetable:
    """不访问票务服务。提供两个会受新截止时间影响的候选和另一成员的车次。"""
    async def search(self, token, *, date, start, end, seat_type, transfer, train_code=None):
        routes = {"北京南": [("G1", "06:30", "11:24"), ("G7", "09:00", "13:37")],
                  "杭州东": [("G1225", "10:02", "11:09")]}
        options = []
        for train, dep, arr in routes[start]:
            if not train_code or train == train_code:
                leg = dict(train=train, ticket_id=train, start=start, end=end, seat=seat_type, price=7200,
                           stock=3, run_date=date, departure=f"{date}T{dep}:00+08:00",
                           arrival=f"{date}T{arr}:00+08:00")
                options.append({"legs": [leg]})
        return dict(options=options, coverage="FIXTURE", observed_at=iso(time.time()), truncated=False)


def train_names(options):
    return sorted(option["legs"][0]["train"] for option in options)


def create_once(store, goal):
    return store.command("101", "create-once", goal, lambda tx: commands.create(tx, "101", dict(goal)))


def _child(pipe, url, clock=None, timetable=None):
    # 每个进程独立构建 Engine、连接池和 Worker。父进程只在事务边界注入事件。
    store = Store(url, clock=clock, lease_seconds=LEASE)
    worker = Worker(store, timetable(clock) if timetable else Timetable(), None, simulated=True)
    owner = f"pid-{os.getpid()}"
    try:
        with store.transaction() as tx:
            tx.conn.scalar(sa.select(sa.func.count()).select_from(trips))
        pipe.send(os.getpid())
        while True:
            op, value = pipe.recv()
            if op == "stop":
                break
            if op in ("create", "race"):
                # 两个进程均到达竞争点之后才放行；不靠睡眠猜测另一个解释器的启动速度。
                pipe.send("ready")
                check(pipe.recv() == "go", "竞争屏障未放行")
            if op == "create":
                reply = create_once(store, value)
            elif op in ("claim", "race"):
                reply = store.claim(owner)
            elif op == "interrupt":
                with store.transaction() as tx:
                    trip = tx.load(value.trip)
                    check(tx.settle(value), "中断点未持有租约")
                    tx.emit(trip, CRASH_MARKER)
                    tx.save(trip)
                    # 已发出删除工作和写通知的 SQL，但未提交。只能由父进程在此处杀掉。
                    pipe.send("uncommitted")
                    pipe.recv()
                    raise AssertionError("故障注入意外放行")
            elif op == "process":
                reply = asyncio.run(worker.process(value))
            elif op == "hold_search":
                for _ in range(5):
                    held = store.claim(owner)
                    check(held is not None, "没有可领取的个人查票任务")
                    if held.kind == "search":
                        snapshot, now = worker.read(held)
                        result = asyncio.run(worker.external(held, snapshot, now))
                        reply = (held, train_names(result["options"]))
                        break
                    asyncio.run(worker.process(held))
                else:
                    raise AssertionError("未在工作预算内拿到查票任务")
            elif op == "finish":
                reply = worker.finish(held, snapshot, result)
            elif op == "drain":
                limit = 12 if value is None else value
                check(type(limit) is int and 1 <= limit <= 60, "工作步数预算不合法")
                for turns in range(limit):
                    if not asyncio.run(worker.once()):
                        reply = turns
                        break
                else:
                    raise AssertionError("待办未收敛")
            else:
                raise ValueError("未知的回放动作")
            pipe.send(reply)
    finally:
        store.engine.dispose()
        pipe.close()


class Child:
    def __init__(self, stack, url, clock=None, timetable=None):
        ctx = mp.get_context("spawn")
        self.pipe, other = ctx.Pipe()
        self.process = ctx.Process(target=_child, args=(other, url, clock, timetable))
        self.process.start()
        other.close()
        stack.callback(self.stop)
        check(self.receive() == self.process.pid, "子进程初始化失败")

    def receive(self):
        check(self.pipe.poll(20), "子进程回复超时")
        return self.pipe.recv()

    def call(self, op, arg=None):
        self.pipe.send((op, arg))
        return self.receive()

    def stop(self):
        if self.process.is_alive():
            try:
                self.pipe.send(("stop", None))
            except (BrokenPipeError, OSError):
                pass
            self.process.join(3)
        if self.process.is_alive():
            self.process.kill()
        self.process.join(5)
        self.pipe.close()


def contest(children, op, arg=None):
    for child in children:
        child.pipe.send((op, arg))
    check(all(c.receive() == "ready" for c in children), "双进程未同时就绪")
    for child in children:
        child.pipe.send("go")
    return [c.receive() for c in children]


def count(tx, table, *conditions):
    return tx.conn.scalar(sa.select(sa.func.count()).select_from(table).where(*conditions))


def set_mandate(store, tid, sid, who, start, latest, revision):
    with store.transaction() as tx:
        trip = tx.load(tid)
        mid = commands.member(trip, who)
        commands.mandate(tx, trip, trip["scopes"][sid], mid, dict(
            scope_id=sid, revision=revision, start=start, earliest="00:00", latest=latest,
            seat_type="2", budget=None, share=True, prefer_late=False, transfer=False,
            min_transfer=20, solo_wait=30, accompanied_wait=30))
        tx.save(trip)
        return mid


def exercise(url, version):
    with ExitStack() as stack:
        store = Store(url, lease_seconds=LEASE)
        stack.callback(store.engine.dispose)
        migrate(store)
        migrate(store)
        with store.transaction() as tx:
            revision = tx.conn.scalar(sa.text("SELECT version_num FROM agent_schema_version"))
            check(revision and count(tx, trips) == 0, "迁移后必须为全新任务库")
            day = iso(tx.now + 2 * 86400)[:10]
            if not store.sqlite:
                check(tx.conn.scalar(sa.text("SELECT ENGINE FROM information_schema.tables "
                    "WHERE table_schema=DATABASE() AND table_name='agent_work'")) == "InnoDB",
                    "工作队列没有使用支持事务和行锁的 InnoDB")

        children = [Child(stack, url), Child(stack, url)]
        check(children[0].process.pid != children[1].process.pid, "需要两个独立进程")
        goal = dict(alias="甲", title="隔离进程回放", date=day, latest="14:00",
                    destination="上海虹桥", same_train=False, max_gap=30)
        first, second = contest(children, "create", goal)
        check(first == second, "同一客户端操作返回了不同的实体")
        tid, sid = first["trip_id"], first["scope_id"]
        try:
            create_once(store, dict(goal, title="异内容"))
        except Problem as conflict:
            check(conflict.status == 409, "幂等内容冲突没有返回 409")
        else:
            raise AssertionError("相同操作号允许了另一份请求")
        with store.transaction() as tx:
            check([count(tx, table) for table in (trips, receipts, events, inbox)] == [1, 1, 1, 1],
                  "创建命令被重复执行或落了多份通知")
            trip = tx.load(tid)
            invitation = commands.update(tx, trip, trip["owner"], "invite", tid, {}, None)
            commands.accept(tx, trip, invitation["invitation_id"], "102", "乙")
            tx.save(trip)
            check(count(tx, jobs, jobs.c.due <= tx.now) == 1, "竞争前只应有一个到期工作项")

        claims = contest(children, "race")
        winners = [index for index, claim in enumerate(claims) if claim]
        check(len(winners) == 1, "同一工作项必须只有一个进程抢占成功")
        index = winners[0]
        winner, survivor, first_lease = children[index], children[1 - index], claims[index]
        check(first_lease.kind == "solve", "领取了意料之外的任务")
        check(winner.call("interrupt", first_lease) == "uncommitted", "未进入事务中断点")
        winner.process.kill()
        winner.process.join(5)
        check(winner.process.exitcode and winner.process.exitcode < 0, "未实现真正的进程崩溃")
        with store.transaction() as tx:
            row = tx.conn.execute(sa.select(jobs).where(jobs.c.id == first_lease.id)).one()
            check(row.owner == first_lease.owner and row.until > tx.now, "未提交结算未能回滚")
            check(count(tx, events, events.c.message == CRASH_MARKER) == 0 and
                  count(tx, inbox) == 3 and tx.load(tid)["seq"] == 2, "出现了未提交的事件或重复投递")
        check(survivor.call("claim") is None, "租约到期前被其他进程抢走")

        # 不推进模拟时钟，也不直接改 until。让数据库自己的时钟决定何时允许接管。
        started = time.monotonic()
        while time.monotonic() - started < LEASE + 5:
            takeover = survivor.call("claim")
            if takeover:
                break
            time.sleep(0.08)
        delay = round((time.monotonic() - started) * 1000)
        check(takeover and takeover.id == first_lease.id and takeover.epoch == first_lease.epoch + 1,
              "接管未推进租约代次")
        check(not store.renew(first_lease), "过期持有者仍能续租")
        check(survivor.call("process", takeover), "接管进程没有成功结算")

        # 用全新的进程重放崩溃前已发出的工作回执，验证不会重复产生业务结果。
        restarted = Child(stack, url)
        check(not restarted.call("process", first_lease), "旧代次回执覆盖了接管结果")
        with store.transaction() as tx:
            check(not count(tx, jobs, jobs.c.id == first_lease.id), "接管任务仍占用队列")
            check(len(tx.load(tid)["scopes"][sid]["runs"]) == 1, "旧回执导致重复提交")

        a = set_mandate(store, tid, sid, "101", "北京南", "14:00", 0)
        held, old_routes = restarted.call("hold_search")
        check(old_routes == ["G1", "G7"], "未获得原委托下的两条路线")
        set_mandate(store, tid, sid, "101", "北京南", "11:30", 1)
        check(not restarted.call("finish"), "旧委托的外部结果意外发布")
        with store.transaction() as tx:
            work = tx.conn.execute(sa.select(jobs).where(jobs.c.id == held.id)).one()
            check(work.revision == held.revision + 1 and work.owner is None and work.due <= tx.now,
                  "运行中的同键工作丢失了新唤醒")
            check(not tx.load(tid)["scopes"][sid]["options"].get(a), "旧候选被写入数据库")
        survivor.call("drain")
        with store.transaction() as tx:
            scope = tx.load(tid)["scopes"][sid]
            routes = train_names(scope["options"][a])
            check(routes == ["G1"] and scope["mandates"][a]["revision"] == 2, "没有采用最新委托")
            check(sum(run["stage"] == "search" and run["target"] == a for run in scope["runs"]) == 1,
                  "同一修订的搜索重复提交")

        b = set_mandate(store, tid, sid, "102", "杭州东", "14:00", 0)
        restarted.call("drain")
        with store.transaction() as tx:
            trip = tx.load(tid)
            scope = trip["scopes"][sid]
            plan = scope["pending"]
            check(plan and plan["gap"] == 15, "恢复后不能达成有效待签方案")
            for mid in (a, b):
                commands.decide(tx, trip, scope, mid, plan["id"], dict(decision="CONFIRM", digest=plan["digest"]))
            tx.save(trip)
        survivor.call("drain")
        with store.transaction() as tx:
            trip = tx.load(tid)
            active = trip["scopes"][sid]["active"]
            check(active and active["id"] == plan["id"] and set(active["confirmed"]) == {a, b},
                  "恢复后未能复核并切换到已签版本")
            check(not count(tx, jobs, sa.or_(jobs.c.owner.is_not(None), jobs.c.due <= tx.now)),
                  "结束时存在无主工作或未执行的到期任务")
            records = tx.conn.execute(sa.select(events.c.seq, events.c.audience)).all()
            deliveries = set(tx.conn.execute(sa.select(inbox.c.seq, inbox.c.member)).all())
            expected = {(seq, person) for seq, audience in records for person in audience}
            check(deliveries == expected and len(records) == trip["seq"], "事件和通知集合不一致")
        return dict(database=version, migration=revision, worker_processes=3,
                    create_receipts=1, winners=len(winners), rollback=True,
                    lease_epochs=[first_lease.epoch, takeover.epoch], takeover_wait_ms=delay,
                    stale_commits=0, routes_before=old_routes, routes_after=routes, active=active["version"],
                    confirmed=len(active["confirmed"]), events=len(records), notifications=len(deliveries))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=["mysql", "sqlite"], default="mysql")
    parser.add_argument("--mysqld", default="mysqld", help="本机 MySQL 服务端可执行文件")
    args = parser.parse_args()
    # macOS 的 TMPDIR 可能非常长；Unix socket 路径长度受限，专用目录权限为 0700。
    with tempfile.TemporaryDirectory(prefix="xin-agent-", dir="/tmp") as folder:
        root = Path(folder).resolve()
        if args.engine == "mysql":
            with temporary_mysql(root, args.mysqld) as (url, version):
                report = exercise(url, "MySQL " + version)
        else:
            report = exercise(sa.URL.create("sqlite", database=str(root / "recovery.db")), "SQLite")
    check(not root.exists(), "临时测试目录未清理")
    print(json.dumps(dict(report, cleaned=True), ensure_ascii=False))


if __name__ == "__main__":
    main()
