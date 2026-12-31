#!/usr/bin/env python3
"""隔离联调：本机临时中间件、四个真实 Java 服务、两个独立 Agent 进程。"""

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

import httpx
import sqlalchemy as sa
import yaml

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
TEMPLATES = ROOT / "config" / "nacos"
JARS = {"member": "member/target/member-0.0.1-SNAPSHOT.jar", "business": "business/target/dist/business.jar",
        "gateway": "gateway/target/dist/gateway.jar", "ticketing-mcp": "ticketing-mcp/target/dist/ticketing-mcp.jar"}
MQ = "docker.m.daocloud.io/apache/rocketmq:5.3.2"
MYSQL = "mysql:5.7"
REDIS = "redis:latest"
LOOP = "127.0.0.1"
sys.path.insert(0, str(ROOT / "ai" / "agents"))

# 只有以下合成原话可交给模型。期望条件只供本人审核模拟和判分，不拼到提示中。
SPEECH = {
    "北京": ("我从北京上车，二等座，只坐直达车。最晚 13:30 到达，票价上限 400 元。", "13:30", 40000),
    "天津": ("我在天津上车，车票不能超过 350 元。只要二等座直达，最晚 13:00 到。", "13:00", 35000),
}


class ExperimentFailure(RuntimeError):
    """只有脚本写死的阶段名可以直接显示，原始请求和服务异常均不透传。"""


class FixtureModel:
    """API 和 Worker 各自只给两份固定合成输入一次额度。失败也消费额度。"""

    def __init__(self, role, directory=None):
        from travel.providers import evaluation_client
        self.client = evaluation_client()
        self.provider, self.model = self.client.provider, self.client.model
        self.role = role
        self.directory = Path.cwd() if directory is None else directory

    def actor(self, system, payload, schema):
        from travel.advisor import INSTRUCTION, decision_contract, decision_schema
        from travel.interpret import SCHEMA, PROMPT

        if self.role == "api" and isinstance(payload, dict) and payload.get("kind") in ("memory", "rule"):
            from travel.references import GUIDE, SCHEMA as SOURCE_SCHEMA
            allow = self.directory / ("reference-allow-" + payload["kind"] + ".json")
            if system == GUIDE and schema == SOURCE_SCHEMA and allow.is_file():
                return payload["kind"] if json.loads(allow.read_text()) == payload else None
            return None

        if self.role == "api" and system == PROMPT and schema == SCHEMA:
            return next((key for key, item in SPEECH.items() if payload == {"text": item[0]}), None)
        if self.role != "worker" or system != INSTRUCTION or not decision_contract(schema):
            return None
        # 只放行本轮匿名的直达候选。若生产投影意外多出凭据、身份、私聊等字段，先于 CLI 拒绝。
        day = payload.get("date")
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return None
        for start, departure in (("北京", "08:00"), ("天津", "09:02")):
            legs = payload.get("options", {}).get("T1", [])
            if len(legs) != 1 or type(legs[0].get("price")) is not int:
                return None
            leg = dict(train="G1001", start=start, end="上海", seat="2", price=legs[0]["price"], run_date=day,
                       departure=f"{day}T{departure}:00+08:00", arrival=f"{day}T12:00:00+08:00")
            if payload == dict(destination="上海", date=day, latest="14:00", max_gap=30, same_train=True,
                    own_request=None, current=None, peers=[dict(peer="P1", proposal=None, current=None)], promises=[],
                    personal=dict(prefer_late=False, solo_wait=30, accompanied_wait=30, min_transfer=30),
                    options={"T1": [leg]}):
                return start if schema == decision_schema(payload) else None
        return None

    async def complete(self, system, payload, schema):
        from travel.providers import ModelError
        start = self.actor(system, payload, schema)
        if not start:
            raise ModelError("UNSAFE_INPUT")
        # 独占创建发生在首次 await 前；进程重启也不能重新消费该会员的同阶段名额。
        alias = {"北京": "A", "天津": "B", "memory": "memory", "rule": "rule"}[start]
        marker = self.directory / ("model-" + alias + ".json")
        try:
            stream = marker.open("x")
        except FileExistsError:
            raise ModelError("BUDGET") from None
        with stream:
            started = time.monotonic()
            try:
                reply = await self.client.complete(system, payload, schema)
            except ModelError as failure:
                safe_codes = {"AUTH", "TIMEOUT", "UNAVAILABLE", "BAD_REQUEST", "RATE_LIMIT",
                              "INVALID_RESPONSE", "BUDGET", "TOOL_CALL", "CONFIG"}
                json.dump({"error": failure.code if failure.code in safe_codes else "MODEL_ERROR",
                           "elapsed_ms": round((time.monotonic() - started) * 1000)}, stream)
                raise
            json.dump(dict(elapsed_ms=round((time.monotonic() - started) * 1000),
                           input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                           cached_tokens=reply.cached_input_tokens, **model_summary(reply.text)), stream)
            return reply


def model_summary(text):
    """只保留闭集字段及覆盖标记以定位遗漏，不保留值、引文、身份或任何自由文本。"""
    from travel.interpret import QUESTIONS, STATES
    try:
        value = json.loads(text)
        if not isinstance(value, dict):
            return {}
        if isinstance(value.get("slots"), dict):
            states = {k: v.get("state") for k, v in value["slots"].items()
                      if k in QUESTIONS and isinstance(v, dict) and v.get("state") in STATES}
            return dict(extracted_fields=sorted(k for k, v in states.items() if v == "VALUE"),
                        unclear_fields=sorted(k for k, v in states.items() if v in ("UNCLEAR", "GROUP")),
                        slot_states=states)
        if "items" in value:
            fields = sorted({r.get("field") for r in value["items"] if isinstance(r, dict) and r.get("field") in QUESTIONS})
            uncertain = sorted({k for k in value.get("unclear", []) if isinstance(k, str) and k in QUESTIONS})
            coverage = {k: v for k, v in value.get("coverage", {}).items()
                        if k in QUESTIONS and isinstance(v, str) and v in {"ABSENT", "VALUE", "UNCLEAR"}}
            return dict(extracted_fields=fields, unclear_fields=uncertain, coverage=coverage)
        action = value.get("action")
        if action in {"PROPOSE", "COUNTER", "ASK_COMMITMENT", "ASK_USER", "WAIT"}:
            return dict(action=action)
        if isinstance(value.get("selections"), list):
            return dict(selected_fields=sorted({r.get("field") for r in value["selections"]
                if isinstance(r, dict) and r.get("field") in {"rule", "seat_type", "prefer_late"}}))
    except (ValueError, TypeError, AttributeError):
        pass
    return {}


def require(ok, message):
    if not ok:
        # 源码保留断言说明；结果只记录固定调用位置，避免路径、回执或上游文本进入报告。
        caller = sys._getframe(1)
        raise ExperimentFailure(f"CHECK_{caller.f_code.co_name}:{caller.f_lineno}")


def progress(message):
    print(message, file=sys.stderr, flush=True)


def password():
    return secrets.token_hex(24)


def docker(*args, data=None, timeout=25):
    # 参数只包含固定镜像、本次新建的资源 ID 和临时文件路径，不在命令行传密码。
    run = subprocess.run(["docker", *args], input=data, text=True, capture_output=True, timeout=timeout)
    if run.returncode:
        raise RuntimeError(f"Docker {args[0]} 失败：{run.stderr[:240] if data is None else '临时库初始化失败'}")
    return run.stdout.strip()


def wait(probe, message, seconds=45, *, interval=.2):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        result = probe()
        if result:
            return result
        time.sleep(interval)
    caller = sys._getframe(1)
    raise ExperimentFailure(f"WAIT_{caller.f_code.co_name}:{caller.f_lineno}")


def bound(port=0):
    sock = socket.socket()
    sock.bind((LOOP, port))
    return sock


def free_pair():
    # RocketMQ 客户端可能连接 broker 的 VIP 端口，即对外监听端口减 2。
    for _ in range(20):
        with bound() as sock:
            number = sock.getsockname()[1]
            try:
                with bound(number - 2):
                    return number
            except OSError:
                pass
    raise RuntimeError("未找到空闲的 Broker 端口对")


class Services:
    def __init__(self, root, cleanup):
        self.root, self.cleanup = root, cleanup
        self.label = "xin-it-" + secrets.token_hex(5)
        self.children = {}
        self.urls = {}
        self.reserved = {}
        self.db = {name: password() for name in ("business", "member", "agent")}
        self.redis_key, self.jwt, self.assertion = password(), password(), password()
        self.internal, self.bridge, self.vault = password(), password(), password()

    def reserve(self, references=False, drop_submit=False, crash_submit=False, partial_members=False):
        self.references = references
        self.crash_submit = crash_submit
        self.drop_submit = drop_submit or crash_submit
        self.partial_members = partial_members
        self.use_proxy = self.drop_submit or partial_members
        for name in (*JARS, "agent", *(("memo", "knowledge") if references else ()),
                     *(("ticketing-proxy",) if self.use_proxy else ())):
            sock = self.cleanup.enter_context(bound())
            self.reserved[name] = sock
            self.urls[name] = f"http://{LOOP}:{sock.getsockname()[1]}"

    def private_file(self, name, content):
        path = self.root / name
        with path.open("x") as target:
            os.chmod(path, 0o600)
            target.write(content)
        return path

    def container(self, name, image, memory, ports, command, env=None, config=None):
        options = ["create", "--pull=never", "--name", self.label + "-" + name, "--network", self.network,
                   "--network-alias", name, "--memory", memory, "--cpus", "1.5"]
        if image == MYSQL:
            options.extend(["--platform", "linux/amd64", "--tmpfs", "/var/lib/mysql:rw,size=384m"])
        for port, host in ports.items():
            options.extend(["-p", f"{LOOP}:{host}:{port}"])
        if env:
            path = self.private_file(name + ".env", "".join(f"{k}={v}\n" for k, v in env.items()))
            options.extend(["--env-file", str(path)])
        cid = docker(*options, image, *command)
        require(re.fullmatch("[0-9a-f]{64}", cid), "新容器 ID 无效")
        self.cleanup.callback(docker, "rm", "-fv", cid)
        if config:
            # 仅复制本次生成的非敏感 Broker 配置，不挂载现有 Compose 的配置或数据。
            path = self.private_file("broker.conf", config)
            path.chmod(0o644)
            docker("cp", str(path), cid + ":/tmp/isolated.conf")
        docker("start", cid)
        endpoint = docker("port", cid, str(next(iter(ports))) + "/tcp")
        require(re.fullmatch("127[.]0[.]0[.]1:[0-9]+", endpoint), f"{name} 未绑定独立回环端口")
        return cid, int(endpoint.split(":")[1])

    def middleware(self):
        host = os.getenv("DOCKER_HOST") or docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        require(host.startswith("unix://"), "只能使用本机 Docker Unix socket")
        docker("image", "inspect", "--format", "{{.Id}}", MYSQL, REDIS, MQ)
        # Docker Desktop 的 --internal 网络不发布回环端口；Java 位于宿主机，使用独立桥接网络。
        self.network = docker("network", "create", "--driver", "bridge", self.label)
        require(re.fullmatch("[0-9a-f]{64}", self.network), "临时网络创建失败")
        self.cleanup.callback(docker, "network", "rm", self.network)
        self.mysql_cid, self.mysql_port = self.container("mysql", MYSQL, "640m", {3306: ""}, [
            "--performance-schema=OFF", "--innodb-buffer-pool-size=64M", "--innodb-log-file-size=12M",
            "--max-connections=65", "--character-set-server=utf8mb4", "--default-time-zone=+08:00"],
            {"MYSQL_ROOT_PASSWORD": password(), "MYSQL_ROOT_HOST": "localhost"})
        self.redis_cid, self.redis_port = self.container("redis", REDIS, "128m", {6379: ""},
            ["sh", "-c", 'exec redis-server --save "" --appendonly no --requirepass "$REDIS_PASSWORD"'],
            {"REDIS_PASSWORD": self.redis_key})
        self.namesrv, self.namesrv_port = self.container("namesrv", MQ, "384m", {9876: ""}, ["sh", "mqnamesrv"],
            {"JAVA_OPT_EXT": "-Xms48m -Xmx128m -XX:ActiveProcessorCount=2"})
        port = free_pair()
        config = (f"brokerClusterName={self.label}\nbrokerName=fixture\nbrokerId=0\nbrokerRole=ASYNC_MASTER\n"
                  f"brokerIP1={LOOP}\nbrokerIP2={LOOP}\nlistenPort={port}\nnamesrvAddr=namesrv:9876\n"
                  "autoCreateTopicEnable=true\nautoCreateSubscriptionGroup=true\nmappedFileSizeCommitLog=16777216\n")
        self.broker, self.broker_port = self.container("broker", MQ, "640m", {port: port, port - 2: port - 2},
            ["sh", "mqbroker", "-n", "namesrv:9876", "-c", "/tmp/isolated.conf"],
            {"JAVA_OPT_EXT": "-Xms96m -Xmx240m -XX:ActiveProcessorCount=2 -XX:G1HeapRegionSize=2m"}, config)
        wait(lambda: self.mq_ready(self.namesrv) and self.mq_ready(self.broker), "临时 RocketMQ 未就绪")
        # 镜像初始化阶段的 mysqld 只开容器内 socket；TCP 真正就绪才可装载项目建表脚本。
        wait(self.database_ready, "临时 MySQL 启动超时", 55)
        self.initialize_database()

    @staticmethod
    def mq_ready(cid):
        require(docker("inspect", "-f", "{{.State.Running}}", cid) == "true", "临时 RocketMQ 进程退出")
        return "boot success" in docker("logs", "--tail", "100", cid)

    def database_ready(self):
        require(docker("inspect", "-f", "{{.State.Running}}", self.mysql_cid) == "true", "临时 MySQL 进程退出")
        return docker("exec", self.mysql_cid, "sh", "-c",
                      'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=SOCKET -Nse "SELECT @@port" '
                      '2>/dev/null || true') == "3306"

    def sql(self, text):
        # 所有建表语句只交给刚刚创建的容器内客户端，绝不接受宿主数据库地址。
        return docker("exec", "-i", self.mysql_cid, "sh", "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=SOCKET --default-character-set=utf8mb4 -BN',
            data=text)

    def initialize_database(self):
        require(self.sql("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name LIKE 'train12306%';") == "0",
                "检测到既有票务库，拒绝初始化")
        migrations = {
            "business": ["20261202-business-reliability", "20261202-business-bounded-retry",
                         "20261207-business-admission-shards", "20261207-business-background-indexes",
                         "20261229-business-order-queue",
                         "20261207-business-full-route-seat-index", "20261207-business-queued-admission",
                         "20261221-business-timetable-batch", "20261226-business-booking-operation"],
            "member": ["20261202-member-reliability", "20261202-member-ticket-closure"],
        }
        for name, secret in self.db.items():
            database = "train12306_" + name
            privileges = "SELECT, INSERT, UPDATE, DELETE" + (", CREATE, INDEX, ALTER" if name == "agent" else "")
            self.sql(f"CREATE DATABASE {database} CHARACTER SET utf8mb4; CREATE USER '{name}'@'%' IDENTIFIED BY '{secret}';"
                     f" GRANT {privileges} ON {database}.* TO '{name}'@'%';")
            if name == "agent":
                continue
            files = [BACKEND / "sql" / (name + ".sql")]
            files.extend(BACKEND / "sql/migrations" / (f + ".sql") for f in migrations[name])
            for path in files:
                self.sql(f"USE {database};\n" + path.read_text(encoding="utf-8"))
        # 只缩减本轮虚构模板编组；真实每日车次、库存、价格由 Business 启动日批产生。
        self.sql((BACKEND / "sql/demo-data.sql").read_text(encoding="utf-8") +
                 "\nUPDATE train_carriage SET row_count=1, seat_count=5 WHERE train_code='G1001';")

    def spawn(self, name, command, stdin=None, *, reuse=False):
        folder = self.root / name
        folder.mkdir(exist_ok=reuse)
        # 白名单环境排除本机凭据、Nacos 引导、代理与模型路由。
        env = {k: os.environ[k] for k in ("LANG", "PATH", "JAVA_HOME", "LC_ALL") if k in os.environ}
        if stdin and stdin.get("codex"):
            # 只继承 CLI 定位自身登录态所需的环境。不读、复制或打印个人文件与配置。
            env.update({k: os.environ[k] for k in ("HOME", "CODEX_HOME") if k in os.environ})
        log_name = "run.log" if not reuse else "run-restarted.log"
        with (folder / log_name).open("wb") as log:
            child = subprocess.Popen(command, cwd=folder, env=env, stdout=log, stderr=log,
                                     stdin=subprocess.PIPE if stdin else subprocess.DEVNULL)
        self.cleanup.callback(stop, child)
        self.children[name] = child
        if stdin:
            child.stdin.write(json.dumps(stdin).encode())
            child.stdin.close()

    def prepare_queue(self):
        # 仅在全新隔离 Broker 上预建主题，避免消费者已启动却要等首单触发路由发现。
        docker("exec", self.broker, "sh", "mqadmin", "updateTopic", "-n", "namesrv:9876",
               "-b", f"{LOOP}:{self.broker_port}", "-t", "XIN_ORDER_REQUESTS", "-r", "4", "-w", "4")

    def start_java(self, jars, *, queued=False, booking=False, cancel_window=False, ui_port=None,
                   poll_only=False, queue_pull_ms=None, ordinary_reserve=None, seat_coalesce_ms=None):
        for name, relative in JARS.items():
            jar = (jars / Path(relative).name) if jars else (BACKEND / relative)
            require(jar.is_file(), f"未构建 {name}")
            template = TEMPLATES / name.upper() / "runtime.yaml"
            cfg = yaml.safe_load(template.read_text())
            cfg.update({"spring.application.name": name, "server.address": LOOP,
                        "server.port": self.reserved[name].getsockname()[1],
                        "auth.jwt-secret": self.jwt, "logging.level.root": "WARN",
                        "spring.main.banner-mode": "off"})
            if name in {"member", "business", "ticketing-mcp"}:
                cfg.update({"infra.redis.host": LOOP, "infra.redis.port": self.redis_port,
                            "spring.data.redis.password": self.redis_key})
            if name in {"member", "business"}:
                cfg.update({"infra.mysql.host": LOOP, "infra.mysql.port": self.mysql_port,
                            "spring.datasource.username": name, "spring.datasource.password": self.db[name],
                            "spring.datasource.hikari.maximum-pool-size": 6, "spring.datasource.hikari.minimum-idle": 1,
                            "admin.anonymous-enabled": False, "internal.service-key": self.internal})
            if name == "business":
                cfg.update({"member.service-url": self.urls["member"], "orders.queue.enabled": queued,
                            "orders.booking-intents.enabled": booking, "orders.booking-intents.bridge-key": self.bridge,
                            "railway.fixed-timetable.horizon-days": 3, "infra.rocketmq.address": f"{LOOP}:{self.namesrv_port}"})
                if poll_only:
                    # 新旧包在同一份配置模板下对照时，可以显式还原原版定时派发方式。
                    cfg.update({"orders.seat-commit-wakeup": False, "orders.ticket-delivery-commit-wakeup": False})
                if ordinary_reserve is not None:
                    # 只在当前临时实例做 JMeter 对照，0 表示直接使用连接池。
                    cfg["orders.ordinary-db-reserve"] = ordinary_reserve
                if seat_coalesce_ms is not None:
                    # 同一应用包只替换隔离实例的占座间隔，保留受理开关。
                    cfg["orders.seat-coalesce-ms"] = seat_coalesce_ms
                if queue_pull_ms is not None:
                    # 仅覆盖该隔离进程的合批间隔，不写回公共模板或 Nacos。
                    cfg["orders.queue.pull-interval-ms"] = queue_pull_ms
                if cancel_window:
                    # 独立的取消场景给会员预留排队时间。既不改状态，也不绕过票务的原子取消条件。
                    cfg.update({"orders.seat-commit-wakeup": False,
                                "orders.recovery-scan-ms": 45000, "orders.recovery-delay-ms": 45000})
            if name == "ticketing-mcp":
                cfg.update({"services.gateway.url": self.urls["gateway"], "ticketing.mcp.reference-secret": password(),
                            "ticketing.mcp.queue-status-enabled": queued, "ticketing.mcp.booking-enabled": booking,
                            "ticketing.mcp.booking-bridge-key": self.bridge})
                if ui_port:
                    # 浏览器换取个人委托也会抵达 MCP 自身的 Origin 校验，须与临时网关一致。
                    cfg["ticketing.mcp.allowed-origins"].append(f"http://{LOOP}:{ui_port}")
            if name == "gateway":
                # 复用实际谓词和过滤器，只将服务发现地址换为本轮子进程，不注册知识库或其他服务。
                targets = {"member": "member", "business": "business", "agent-api": "agent",
                           "ticketing-auth": "ticketing-mcp"}
                key = "spring.cloud.gateway.routes"
                cfg[key] = [dict(r, uri=self.urls[targets[r["id"]]]) for r in cfg[key] if r["id"] in targets]
                cfg["agent.assertion-secret"] = self.assertion
                if ui_port:
                    # 浏览器保留真实 Origin；只为本轮页面放行精确来源，不改公共或私有 Nacos 配置。
                    cors = cfg["spring.cloud.gateway.globalcors.cors-configurations"]["[/**]"]
                    cors["allowedOriginPatterns"].append(f"http://{LOOP}:{ui_port}")
            config = self.private_file(name + ".yaml", yaml.safe_dump(cfg, allow_unicode=True))
            self.reserved[name].close()
            self.spawn(name, ["java", "-Xms32m", "-Xmx192m", "-XX:ActiveProcessorCount=2",
                "-XX:TieredStopAtLevel=1", "-Duser.timezone=Asia/Shanghai", f"-Duser.home={self.root / name}",
                "-Dspring.cloud.bootstrap.enabled=false", "-Dspring.cloud.nacos.config.enabled=false",
                "-Dspring.cloud.nacos.discovery.enabled=false", "-Dspring.cloud.discovery.enabled=false",
                "-Dspring.cloud.sentinel.enabled=false", "-jar", str(jar), f"--spring.config.location={config.as_uri()}"])

    def healthy(self, names=None):
        for name, child in self.children.items():
            require(child.poll() is None, f"{name} 进程退出")
        for name in self.urls if names is None else names:
            url = self.urls[name]
            try:
                with socket.create_connection((LOOP, int(url.rsplit(":", 1)[-1])), timeout=.3):
                    pass
            except OSError:
                return False
        return True

    def start_references(self, members):
        ports = {name: self.reserved[name].getsockname()[1] for name in ("memo", "knowledge")}
        for name in ports:
            self.reserved[name].close()
        self.spawn("references", [sys.executable, str(Path(__file__).resolve()), "--child", "references"],
                   dict(members=members, memo_port=ports["memo"], knowledge_port=ports["knowledge"]))
        wait(lambda: (self.root / "references/credentials.json").exists()
             or self.children["references"].poll() is not None, "资料 MCP 启动超时")
        require(self.children["references"].poll() is None, "资料 MCP 进程退出")

    def start_proxy(self):
        port = self.reserved["ticketing-proxy"].getsockname()[1]
        self.reserved["ticketing-proxy"].close()
        self.spawn("ticketing-proxy", [sys.executable, str(Path(__file__).resolve()), "--child", "proxy"],
                   dict(port=port, target=self.urls["ticketing-mcp"], hold=self.crash_submit,
                        drop_submit=self.drop_submit, fail_prepare_at=2 if self.partial_members else None))

    def start_agents(self, *, booking=False, codex=False, poll_seconds=.3):
        from travel.__main__ import migrate
        from travel.storage import Store

        url = sa.URL.create("mysql+pymysql", username="agent", password=self.db["agent"], host=LOOP,
                            port=self.mysql_port, database="train12306_agent", query={"charset": "utf8mb4"})
        store = Store(url)
        try:
            migrate(store)
        finally:
            store.engine.dispose()
        endpoint = self.urls["ticketing-proxy" if self.use_proxy else "ticketing-mcp"]
        cfg = dict(url=url.render_as_string(hide_password=False), vault=self.vault,
                   ticketing=endpoint + "/mcp", booking=booking, codex=codex,
                   lease_seconds=4 if self.crash_submit else 60, poll_seconds=poll_seconds)
        self.worker_cfg = cfg
        self.spawn("worker", [sys.executable, str(Path(__file__).resolve()), "--child", "worker"], cfg)
        port = self.reserved["agent"].getsockname()[1]
        self.reserved["agent"].close()
        api = dict(cfg, port=port, assertion=self.assertion)
        if self.references:
            # 资料地址仅给 API，Worker 没有额外的长期记忆或知识库访问范围。
            api.update(memory=self.urls["memo"] + "/mcp", knowledge=self.urls["knowledge"] + "/mcp")
        self.api_cfg = api
        self.spawn("agent", [sys.executable, str(Path(__file__).resolve()), "--child", "api"], api)

    def start_ui(self, port):
        # 浏览器使用已经构建的真正用户端；只将本次生成的网关和夹具控制参数传给 UI 进程。
        dist = ROOT / "frontend/web/dist"
        require((dist / "index.html").is_file(), "请先构建用户端")
        members = [u.subject for u, _ in self.members]
        control = password()
        cfg = dict(port=port, gateway=self.urls["gateway"], dist=str(dist), members=members,
                   jwt=self.jwt, redis_port=self.redis_port, redis_password=self.redis_key, control=control,
                   finish_path=str(self.root / "ui/finish"),
                   credentials=str(self.root / "references/credentials.json") if self.references else None)
        self.spawn("ui", [sys.executable, str(Path(__file__).resolve()), "--child", "ui"], cfg)
        path = self.private_file("ui/control.header", "X-Fixture-Control: " + control + "\n")
        wait(lambda: self.children["ui"].poll() is None and (self.root / "ui/ready").exists(), "UI 启动失败")
        return dict(url=f"http://{LOOP}:{port}", control_file=str(path))

    def interrupted_submit(self, user, path, proof, request, oid):
        # 暂停 Worker，保证 API 崩溃前本地状态尚未被后台核单改写；没有改任务或订单状态。
        stop(self.children["worker"])
        with ThreadPoolExecutor(max_workers=1) as threads:
            pending = threads.submit(user.call, "POST", path + "/confirm", proof, key=request)
            try:
                marker = self.root / "ticketing-proxy/metrics.json"
                wait(lambda: marker.exists() and json.loads(marker.read_text())["held_submit_replies"] == 1,
                     "真实提交没有到达可控崩溃点", 15)
                require(re.fullmatch(r"[0-9a-f]{32}", oid), "意图格式不符")
                statuses = self.sql("SELECT JSON_SEARCH(state, 'one', 'SUBMITTING', NULL, '$.scopes.*.operations.*.status') "
                                    "FROM train12306_agent.agent_trip;")
                require(statuses and statuses != "NULL", "API 崩溃前未持久化提交阶段")
                old_pid = self.children["agent"].pid
                self.children["agent"].kill()
                self.children["agent"].wait(5)
                require(self.children["agent"].returncode < 0, "未实现真实 API 崩溃")
                try:
                    pending.result(timeout=5)
                except Exception:
                    pass
                else:
                    raise ExperimentFailure("API 崩溃后原请求意外返回成功")
            finally:
                # 只释放测试代理，不给旧请求伪造成功回包。
                if not (self.root / "ticketing-proxy/release").exists():
                    self.private_file("ticketing-proxy/release", "")
        self.spawn("agent", [sys.executable, str(Path(__file__).resolve()), "--child", "api"], self.api_cfg, reuse=True)
        wait(lambda: self.children["agent"].poll() is None and port_ready(self.urls["agent"]), "API 重启超时")
        require(self.children["agent"].pid != old_pid, "API 进程未替换")
        recovered = user.call("GET", path)
        require(recovered["id"] == oid and recovered["status"] in ("SUBMITTING", "UNKNOWN"), "提交状态未从数据库恢复")
        self.spawn("worker", [sys.executable, str(Path(__file__).resolve()), "--child", "worker"], self.worker_cfg, reuse=True)
        self.restart_proof = dict(api_crashes=1, api_restarts=1, worker_restarts=1,
                                  recovered_status=recovered["status"], same_operation=True)
        # 原点击号重放走原收据，不能再次执行提交工具。
        return user.call("POST", path + "/confirm", proof, key=request)

    def diagnostic(self):
        # 只列异常类别，不打印真实请求、完整连接地址、服务端返回或随机令牌。
        for name in self.children:
            for alias in ("A", "B", "memory", "rule"):
                marker = self.root / name / f"model-{alias}.json"
                if marker.exists():
                    try:
                        item = json.loads(marker.read_text())
                        state = item.get("error", "REPLIED")
                        for key in ("elapsed_ms", "input_tokens", "cached_tokens", "output_tokens"):
                            if type(item.get(key)) is int:
                                state += f" {key}={item[key]}"
                    except ValueError:
                        state = "INCOMPLETE"
                    progress(f"{name}-{alias}: {state}")
            log = "\n".join(p.read_text(errors="replace") for p in (self.root / name).glob("run*.log"))
            labels = re.findall(r"(?:Caused by: |^)([\w.$]+(?:Exception|Error))", log, re.MULTILINE)
            if labels:
                progress(f"{name} 异常类别: {', '.join(dict.fromkeys(labels[-8:]))}")

    def fault_diagnostics(self):
        # 只读本次隔离实例的状态码，不保留操作号、旅客、令牌或错误正文。
        result = {}
        marker = self.root / "ticketing-proxy/metrics.json"
        try:
            if marker.exists():
                result["transport"] = json.loads(marker.read_text())
            if hasattr(self, "mysql_cid"):
                raw = self.sql("SELECT JSON_EXTRACT(state, '$.scopes.*.operations.*.status') FROM train12306_agent.agent_trip;")
                if raw and raw != "NULL":
                    from travel.booking import LOCAL, POLL, TERMINAL
                    states = json.loads(raw)
                    result["operation_states"] = [s if s in LOCAL | POLL | TERMINAL else "OTHER" for s in states]
        except Exception:
            result["state_snapshot_unavailable"] = True
        return result

    def call_records(self):
        # 退出栈在临时目录删除前采集；失败和未完成也保留，绝不输出提示词或模型正文。
        records = {}
        for role in ("agent", "worker"):
            for alias in ("A", "B", "memory", "rule"):
                marker = self.root / role / f"model-{alias}.json"
                if not marker.exists():
                    continue
                try:
                    raw = json.loads(marker.read_text())
                    if not isinstance(raw, dict):
                        raise ValueError("invalid metadata")
                    error = raw.get("error")
                    known = {"AUTH", "TIMEOUT", "CONFIG", "RATE_LIMIT", "UNAVAILABLE", "INVALID_RESPONSE",
                             "BAD_REQUEST", "TOOL_CALL", "BUDGET", "MODEL_ERROR"}
                    state = "REPLIED" if type(raw.get("elapsed_ms")) is int else "INCOMPLETE"
                    if "error" in raw:
                        state = error if isinstance(error, str) and error in known else "MODEL_ERROR"
                    item = {k: raw[k] for k in ("elapsed_ms", "input_tokens", "output_tokens", "cached_tokens")
                            if type(raw.get(k)) is int and raw[k] >= 0}
                    if "slot_states" in raw:
                        summary = {"slots": {k: {"state": s} for k, s in raw["slot_states"].items()}}
                    elif "extracted_fields" in raw:
                        summary = {"items": [{"field": k} for k in raw["extracted_fields"]],
                                   "unclear": raw.get("unclear_fields", []), "coverage": raw.get("coverage", {})}
                    elif "selected_fields" in raw:
                        summary = {"selections": [{"field": k} for k in raw["selected_fields"]]}
                    else:
                        summary = {"action": raw.get("action")}
                    item.update(model_summary(json.dumps(summary)))
                    records[f"{role}-{alias}"] = dict(item, status=state)
                except (ValueError, OSError):
                    records[f"{role}-{alias}"] = {"status": "INCOMPLETE"}
        return records

    def model_report(self, trip):
        from travel.providers import EVAL_EFFORT, EVAL_MODEL

        calls = self.call_records()
        expected = {"agent-A", "agent-B", "worker-A", "worker-B"}
        if self.references:
            expected.update(("agent-memory", "agent-rule"))
        require(set(calls) == expected and all(c["status"] == "REPLIED" for c in calls.values()), "CLI 调用未完成")
        # 只取本轮任务的 Worker 运行记录；不读整个任务聚合，也不把工具参数和目标 ID 输出。
        tid, sid = trip["trip_id"], trip["scope_id"]
        require(all(re.fullmatch("[0-9a-f]{32}", key) for key in (tid, sid)), "旅行引用格式不符")
        raw = self.sql(f"""SELECT JSON_EXTRACT(state, '$.scopes."{sid}".runs')
                           FROM train12306_agent.agent_trip WHERE id='{tid}';""")
        return dict(provider="codex", model=EVAL_MODEL, effort=EVAL_EFFORT, cli_calls=len(calls),
                    calls=calls, worker=worker_metrics(json.loads(raw)))


def agent_child(role):
    cfg = json.load(sys.stdin)
    if role == "references":
        from isolated_reference_sources import source_child
        return source_child(cfg)
    if role == "proxy":
        from isolated_mcp_proxy import serve
        return serve(cfg)
    if role == "ui":
        from isolated_frontend import serve
        return serve(cfg)
    if cfg.get("source"):
        source = Path(cfg["source"]).resolve()
        # 仅回退夹具允许载入本轮临时目录的归档代码；不开模型、不开放旧版新写。
        require(source.is_relative_to(Path.cwd().parent) and not cfg.get("codex") and cfg["booking"] is False,
                "归档代码范围或模式不符")
        sys.path.insert(0, str(source))
        import travel
        from travel.common import digest
        require(Path(travel.__file__).resolve().is_relative_to(source), "没有实际载入归档模块")
        files = sorted(p for name in ("travel", "benchmark") for p in (source / name).glob("*.py"))
        actual = digest([(str(p.relative_to(source)), p.read_text(encoding="utf-8")) for p in files])
        require(actual == cfg["source_hash"], "归档工作流指纹不符")
        with (Path.cwd() / "source-version.json").open("x") as output:
            json.dump(dict(workflow_hash=actual, archived_modules=True), output)
    from travel.access import Vault
    from travel.api import create_app
    from travel.booking import BookingExecution
    from travel.booking_client import BookingClient
    from travel.mcp_clients import TicketingClient
    from travel.storage import Store
    from travel.worker import Worker
    import uvicorn

    # 两个子进程使用正式组件，测试只替换配置来源，不读取开发环境 Nacos。Worker 没有断言密钥。
    model = FixtureModel(role) if cfg.get("codex") else None
    if cfg.get("interpret_record"):
        require(role == "api" and not model, "记录回放只能替换隔离API的提取器")
        from isolated_interpret_replay import RecordedInterpretation
        model = RecordedInterpretation(cfg["interpret_record"])
    store = Store(cfg["url"], lease_seconds=cfg.get("lease_seconds", 60))
    if not cfg.get("source") and hasattr(os, "mkfifo"):
        # 临时 API 和 Worker 的父目录相同，退出时由夹具清理；封存的旧包仍按原方式运行。
        store.wake_path = Path.cwd().parent / "work.fifo"
    tickets = TicketingClient(cfg["ticketing"])
    vault = Vault(cfg["vault"])
    executor = BookingExecution(store, BookingClient(cfg["ticketing"]), vault, enabled=cfg["booking"])
    if role == "worker":
        async def serve():
            # 让取消传到 ModelClient.finally，连同正在运行的独立 CLI 进程组一起回收。
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
            await Worker(store, tickets, vault, booking=executor, model=model).serve(cfg.get("poll_seconds", .3))
        try:
            asyncio.run(serve())
        except asyncio.CancelledError:
            pass
    else:
        sources = {}
        if cfg.get("memory") and cfg.get("knowledge"):
            from isolated_reference_sources import observed
            from travel.mcp_clients import MemoClient, KnowledgeClient
            counters, path = Counter(), Path.cwd() / "reference-metrics.json"
            sources = dict(memo=observed(MemoClient(cfg["memory"], subject_bound=True), path, counters),
                           knowledge=observed(KnowledgeClient(cfg["knowledge"]), path, counters))
        app = create_app(store, tickets, vault, cfg["assertion"], booking=executor, model=model, **sources)
        uvicorn.run(app, host=LOOP, port=cfg["port"], access_log=False, log_level="warning",
                    timeout_graceful_shutdown=2)


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(6)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(3)


def port_ready(url):
    try:
        with socket.create_connection((LOOP, int(url.rsplit(":", 1)[-1])), timeout=.3):
            return True
    except OSError:
        return False


@contextmanager
def isolated(*, jars=None, queued=False, booking=False, cancel_window=False, codex=False, references=False,
             drop_submit=False, crash_submit=False, partial_members=False, ui_port=None, report=None,
             poll_seconds=.3):
    """复用入口限本脚本临时拓扑；只读验收不打开购票或取消开关。"""
    with tempfile.TemporaryDirectory(prefix="xin-stack-") as path, ExitStack() as cleanup:
        test = Services(Path(path), cleanup)
        if report is not None:
            # 先注册，最后执行；先停止子进程，再读取本轮模型标记文件。
            cleanup.callback(lambda: report.update(model_calls=test.call_records()))
        progress("准备独立 MySQL、Redis、RocketMQ")
        try:
            test.middleware()
            if queued:
                test.prepare_queue()
            test.reserve(references, drop_submit, crash_submit, partial_members)
            progress("启动 Gateway、Member、Business、ticketing-mcp、Agent API 和 Worker")
            test.start_java(jars, queued=queued, booking=booking, cancel_window=cancel_window, ui_port=ui_port)
            if test.use_proxy:
                test.start_proxy()
            if references:
                wait(lambda: test.healthy(JARS), "Java 服务未就绪，无法绑定临时会员")
                http = cleanup.enter_context(httpx.Client(base_url=test.urls["gateway"], timeout=60, trust_env=False))
                test.members = [(Member(http, "19900001101"), "北京"), (Member(http, "19900001102"), "天津")]
                test.start_references([user.subject for user, _ in test.members])
            test.start_agents(booking=booking, codex=codex, poll_seconds=poll_seconds)
            wait(test.healthy, "临时 Java 或 Python 应用启动超时")
            yield test
        except Exception:
            test.diagnostic()
            if report is not None:
                report["failure_context"] = test.fault_diagnostics()
            raise


class Member:
    def __init__(self, http, mobile):
        self.http, self.token = http, None
        self.call("POST", "/member/member/send-code", {"mobile": mobile})
        # 项目 Member 的开发验证码，照常调用发送和登录端点，不自行签发会员身份。
        credentials = {"mobile": mobile, "code": "8888"}
        wrong = http.post("/member/member/login", json=dict(credentials, code="0000"))
        require(wrong.status_code in (401, 403) or wrong.status_code == 200 and wrong.json()["success"] is False,
                "错误登录码被错误接受")
        logged_in = self.call("POST", "/member/member/login", credentials)
        self.token, self.subject = logged_in["token"], str(logged_in["id"])
        require(re.fullmatch(r"[1-9][0-9]{0,18}", self.subject), "临时会员身份不符")
        self.grant = self.call("POST", "/ticketing-auth/delegations", dict(
            scopes=["rail:read"], orderIds=[], requestIds=[], ttlSeconds=600))["accessToken"]

    def call(self, method, path, body=None, status=200, key=None):
        headers = {"X-Operation-Id": key or secrets.token_hex(16)}
        if self.token:
            headers["token"] = self.token
        response = self.http.request(method, path, headers=headers, json=body)
        require(response.status_code == status,
                f"{method} {path.split('/')[1]}:{path.split('/')[-1][:12]} 预期 {status} 实际 {response.status_code}")
        if status != 200:
            return
        data = response.json()
        if path.startswith(("/member/", "/business/")):
            require(data["success"], "会员或票务操作未成功")
            return data.get("content")
        return data


async def verify_mcp(url, group, day):
    from travel.mcp_clients import TicketingClient

    client = TicketingClient(url + "/mcp")
    refs, fares = [], []
    for user, start in group:
        result = await client.search(user.grant, date=day, start=start, end="上海", seat_type="2", transfer=False)
        require(len(result["options"]) == 1, f"{start} 缺少预期直达候选")
        leg = result["options"][0]["legs"][0]
        require(leg["train"] == "G1001" and leg["run_date"] == day and leg["stock"] == 5, "模拟运行实例不匹配")
        progress("核对个人报价：" + start)
        require(await client.quote(user.grant, leg), "个人票价或库存核验未通过")
        fares.append(leg["price"])
        refs.append(leg["capacity_ref"])
    # 分别验证有剩余和超出同一重叠区间余量两种组合。每个引用均表示一名未购乘客。
    grant = group[0][0].grant
    pair = await client.capacity(grant, refs)
    full = await client.capacity(grant, refs * 3)
    require(pair == "FEASIBLE_AT_CHECK" and full == "INFEASIBLE", "同车重叠区间容量结论不正确")
    return dict(fares_cents=fares, capacity_two=pair, capacity_six=full)


def worker_metrics(runs):
    totals = {key: sum(row[key] for row in runs) for key in (
        "model_calls", "mcp_calls", "schema_checks", "schema_rejected", "tool_errors", "tool_timeouts", "rejected")}
    tools = Counter(name for row in runs for name in row["tools"])
    required = {"search_direct", "check_offer", "check_group_capacity"}
    if not required <= tools.keys() <= required | {"get_search_window"}:
        raise ExperimentFailure("本次工具轨迹不完整或越界")
    if (totals["model_calls"] != 2 or not totals["schema_checks"] == totals["mcp_calls"] == sum(tools.values())
            or any(totals[k] for k in ("schema_rejected", "tool_errors", "tool_timeouts", "rejected"))):
        raise ExperimentFailure("Worker 模型或 MCP 的实测次数、校验或错误不符合预期")
    return dict(totals, tools=dict(tools))


def interpreted(user, path, scope_id, start):
    from travel.providers import EVAL_MODEL

    text, latest, cents = SPEECH[start]
    draft = user.call("POST", path + "/me/interpret", {"scope_id": scope_id, "text": text})
    # 严格比较后才模拟本人保存，缺字段、含糊条件或新增授权均中止，不回填预设值。
    expected = dict(start=start, seat_type="2", transfer=False, latest=latest, budget=cents)
    # 只报告已知字段的差异类型，不记录模型自由文本、原话或未知字段名。
    fields = draft["fields"]
    issues = []
    if draft["model"] != EVAL_MODEL or draft["status"] != "MODEL":
        issues.append("SOURCE")
    if draft["questions"]:
        issues.append("CLARIFICATION")
    if fields.keys() - expected.keys():
        issues.append("EXTRA_FIELD")
    for name, value in expected.items():
        if name not in fields:
            issues.append(f"MISSING_{name}")
        elif type(fields[name]) is not type(value) or fields[name] != value:
            issues.append(f"INVALID_{name}")
    if issues:
        alias = "A" if start == "北京" else "B"
        raise ExperimentFailure(f"自然语言草稿未通过本人字段核验：{alias} " + ",".join(issues))
    return draft["fields"]


def private_decision(user, resource, plan, alias):
    from travel.providers import EVAL_MODEL

    private = user.call("GET", resource + "/me")
    choice = private["scopes"][0]["decision"]
    path = next(p for p in plan["paths"] if p["member_id"] == private["member_id"])
    if (not choice or choice["provider"] != "codex" or choice["model"] != EVAL_MODEL
            or choice["status"] not in ("MODEL", "CORRECTED") or choice["action"] != "PROPOSE"
            or choice["train"] != path["legs"][0]["train"] or choice["train"] != "G1001"):
        raise ExperimentFailure("缺少本人模型提议或发生规则降级")
    return dict(member=alias, action=choice["action"], train=choice["train"], status=choice["status"],
                elapsed_ms=choice["elapsed_ms"])


def verify_api(group, day, *, codex=False, references=None, interval=.2):
    a, b = (entry[0] for entry in group)
    trip = a.call("POST", "/agent-api/trips", dict(alias="甲", title="临时同行", destination="上海",
                                                   date=day, latest="14:00", same_train=True))
    resource = "/agent-api/trips/" + trip["trip_id"]
    invite = a.call("POST", resource + "/invitations", {})
    b.call("GET", resource, status=404)
    b.call("POST", "/agent-api/invitations/" + invite["invitation_id"] + "/accept", {"alias": "乙"})
    a.call("PUT", resource + "/me/access", dict(access_token=b.grant), status=403)
    if references:
        references.before_mandates(resource, trip["scope_id"])
    for user, start in group:
        fields = interpreted(user, resource, trip["scope_id"], start) if codex else dict(
            start=start, seat_type="2", transfer=False)
        user.call("PUT", resource + "/me/mandate", dict(scope_id=trip["scope_id"], revision=0,
                  access_token=user.grant, share=True, **fields))
    if references:
        references.after_mandates()

    def snapshot():
        return a.call("GET", resource)["scopes"][0]

    pending = wait(lambda: snapshot()["pending"], "Worker 未能产生待签方案", 130 if codex else 30, interval=interval)
    require(len(pending["paths"]) == 2 and not pending["confirmed"], "待签人数或初始签名不正确")
    observations = {}
    if codex:
        observations["verified_drafts"] = len(group)
        observations["decisions"] = [private_decision(user, resource, pending, alias)
                                     for alias, (user, _) in zip(("A", "B"), group)]
    for user, _ in group:
        user.call("POST", "/agent-api/proposals/" + pending["id"] + "/decisions",
                  dict(digest=pending["digest"], decision="CONFIRM"))
    active = wait(lambda: snapshot()["active"], "签字后的逐段核价与容量检查未通过", 30, interval=interval)
    require(active["id"] == pending["id"] and len(active["confirmed"]) == 2
            and active["capacity"] == "FEASIBLE_AT_CHECK" and active["gap"] == 0, "共同版本复核失败")
    return trip, active["id"], dict(version=active["version"], confirmations=len(active["confirmed"]),
                                   gap=active["gap"], capacity=active["capacity"], **observations)


def ticket_challenge(services, user, op):
    # 只有本次脚本创建的临时 Redis 实例中，才允许测试夹具读取自己刚刚请求的挑战。
    # 不写入固定答案，不绕过生成、验码、归属、用途、版本、消费与防重。
    endpoint = "/business/internal/ticketing/intents/" + op["intent_id"]
    review = user.call("GET", endpoint + "/review?operationId=" + op["id"])
    record, leg = review["status"], op["leg"]
    require(record["operationId"] == op["id"] and record["operationType"] == op["type"]
            and record["intentId"] == op["intent_id"] and record["version"] == op["version"]
            and record["businessState"] == "AWAITING_CONFIRMATION" and not record["operationTerminal"]
            and record["runDate"] == leg["run_date"] and record["trainCode"] == leg["train"]
            and record["start"] == leg["start"] and record["end"] == leg["end"]
            and record["seatType"] == leg["seat"] and record["totalCents"] == record["unitPriceCents"] == leg["price"]
            and record["quantity"] == 1 and review["passengerNames"] == ["隔离乘客"], "本人复核信息不一致")
    challenge = secrets.token_hex(16)
    image = user.http.get("/business/kaptcha/image-code/" + challenge, headers={"token": user.token})
    require(image.status_code == 200 and image.headers.get("content-type") == "image/jpeg"
            and image.content.startswith(bytes.fromhex("ffd8")), "未收到票务图形挑战")

    def fixture_value():
        return docker("exec", services.redis_cid, "sh", "-c",
                      'REDISCLI_AUTH="$REDIS_PASSWORD" exec redis-cli --raw -n 6 GET "$1"', "challenge", challenge)

    code = fixture_value()
    require(re.fullmatch("[A-Za-z0-9]{4}", code), "本次图形码没有在隔离实例生成")
    body = dict(operationId=op["id"], version=record["version"], imageCodeToken=challenge, imageCode=code)
    endpoint += "/confirm"
    user.call("POST", endpoint, dict(body, imageCode="ZZZZ" if code.lower() != "zzzz" else "0000"), status=409)
    proof = user.call("POST", endpoint, body)
    require(proof["operationId"] == op["id"] and proof["intentId"] == op["intent_id"]
            and proof["version"] == record["version"] + 1 and not fixture_value(), "票务确认未绑定原意图或未消费")
    user.call("POST", endpoint, dict(body, version=proof["version"]), status=409)
    return {"confirmation_ref": proof["confirmationRef"], "version": proof["version"]}


def approve(services, user, other, op, *, recover_prepare=False):
    path = "/agent-api/booking-intents/" + op["id"]
    other.call("GET", path, status=404)
    purchase = op["type"] == "PURCHASE"
    scopes = ["rail:read", "booking:read"] + (["passengers:read", "booking:write"] if purchase else ["booking:cancel"])
    ids = [op["id"]] if purchase else [op["id"], op["original_id"]]
    grant = user.call("POST", "/ticketing-auth/delegations", dict(
        scopes=scopes, operationIds=ids, orderIds=[], requestIds=[], ttlSeconds=600))["accessToken"]
    auth = user.call("PUT", path + "/access", dict(access_token=grant))
    require(auth["status"] == ("NEEDS_PASSENGER" if purchase else "READY_TO_PREPARE"),
            "意图授权未处于可准备阶段")
    req = {}
    if purchase:
        require(len(auth["passengers"]) == 1 and "隔离乘客" not in auth["passengers"][0]["label"],
                "会员授权未返回唯一的脱敏乘车人")
        req["passenger_ref"] = auth["passengers"][0]["passenger_ref"]
    pending = user.call("POST", path + "/prepare", req)
    if recover_prepare:
        require(pending["id"] == op["id"] and pending["status"] == "PREPARING", "准备故障未实际进入待核状态")
        first_user, first_path, first_oid, sid = services.partial_anchor
        first = first_user.call("GET", first_path + "/me")
        own = next(s for s in first["scopes"] if s["id"] == sid)
        require(own["fixed_count"] == 1 and first_user.call("GET", "/agent-api/booking-intents/" + first_oid)["status"] == "ISSUED",
                "另一成员准备失败影响了已出票事实")
        require(services.sql("SELECT COUNT(*) FROM train12306_member.ticket;") == "1", "局部恢复前出票数异常")
        user.call("POST", path + "/reconcile", {})
        reset = wait(lambda: user.call("GET", path)["status"] == "NEEDS_ACCESS", "原号未确认可重新准备", 15)
        require(reset, "准备阶段没有按原号恢复")
        services.partial_proof = dict(first_fixed_during_failure=1, failed_prepare_status="PREPARING",
                                      reset_after_original_check="NEEDS_ACCESS", same_second_operation=True)
        # 至多一次恢复，重新授权和选人仍由第二名会员显式完成，不能生成另一个购买操作号。
        return approve(services, user, other, op)
    require(pending["status"] == "PREPARED", f"意图未就绪：{pending['status']}")
    proof = ticket_challenge(services, user, pending)
    # 复用同号模拟网络重放，再用新点击 ID 重复一次。目标操作号和确认引用始终不变。
    request = secrets.token_hex(16)
    first = (services.interrupted_submit(user, path, proof, request, op["id"])
             if services.crash_submit and purchase else user.call("POST", path + "/confirm", proof, key=request))
    for key in (request, secrets.token_hex(16)):
        duplicate = user.call("POST", path + "/confirm", proof, key=key)
        require(duplicate["id"] == first["id"] == op["id"], "重复确认生成了新操作")
    user.call("POST", path + "/reconcile", {})
    return first, grant


def verify_write(services, users, trip, plan_id, mode):
    from travel.booking_client import BookingClient

    user, other = (pair[0] for pair in users)
    user.call("POST", "/member/passenger/save", {"name": "隔离乘客", "idCard": "000000000000000000", "type": "1"})
    op_url = "/agent-api/scopes/" + trip["scope_id"] + "/booking-intents"
    op = user.call("POST", op_url, dict(plan_id=plan_id, slot=0))
    require(op["status"] == "NEEDS_ACCESS" and op["type"] == "PURCHASE", "初始购买状态异常")
    require(op["id"] == user.call("POST", op_url, dict(plan_id=plan_id, slot=0))["id"], "重复预约生成新意图")
    path = "/agent-api/booking-intents/" + op["id"]
    first, grant = approve(services, user, other, op)
    progress("提交响应：" + first["status"] + "，按原操作核对")
    cancel = mode == "cancel"
    if cancel:
        def eligible():
            current = user.call("GET", path)
            require(current["status"] not in ("ISSUED", "CANCELED", "FAILED", "EXPIRED"),
                    "可取消窗口已结束，停止本轮实验")
            return current if current["cancel_eligible"] is True else None
        # 提交回包丢失时先核清原单；不能根据旧页面或未知状态提前宣称可取消。
        wait(eligible, "尚未取得原单的有效可取消状态", 12)
        request = user.call("POST", path + "/cancel-queue", {})
        require(request["type"] == "CANCEL" and request["id"] != op["id"] and request["original_id"] == op["id"],
                "取消没有绑定到独立操作号")
        canceled, _ = approve(services, user, other, request)
        require(canceled["status"] == "CANCELED", f"取消未成功：{canceled['status']}")
        user.call("POST", path + "/reconcile", {})

    def check_status():
        current = user.call("GET", path)
        require(current["id"] == op["id"] and current["status"] not in ("EXPIRED", "FAILED"),
                f"原单进入异常状态：{current['status']}")
        return current["status"] if current["status"] in ("ISSUED", "CANCELED") else None

    terminal = wait(check_status, "原单未在时限内核清；不能重买", 50)
    require(terminal == ("CANCELED" if cancel else "ISSUED"), "原订单实际终态与预期不符")
    # 测试端以同一会员的受限 MCP 身份独立读回。UI 只看 Agent 操作进度，二者须收敛。
    authoritative = asyncio.run(BookingClient(services.urls["ticketing-mcp"] + "/mcp").status(grant, op["id"]))
    require(authoritative["businessState"] == terminal and authoritative["orderTerminal"],
            "票务 MCP 与 Agent 核对结果不一致")
    if not cancel:
        user.call("POST", path + "/cancel-queue", {}, status=409)

    # 唯一性与扣减审计，限本次空实例。真实业务 API 已走完，不通过 SQL 修改任何订单状态。
    count = 0 if cancel else 1
    orders = services.sql("SELECT COUNT(*) FROM train12306_business.confirm_order;")
    tickets = services.sql("SELECT COUNT(*) FROM train12306_member.ticket;")
    require(orders == "1" and tickets == str(count), "订单数、出票数不符合预期")
    require(services.sql("SELECT COUNT(*) FROM train12306_business.booking_operation;") == ("2" if cancel else "1"),
            "重复点击导致操作重复")
    provider_mode = services.sql("SELECT mode FROM train12306_business.booking_operation WHERE kind='PURCHASE';")
    require(provider_mode == ("QUEUED" if mode == "queued" else "ORDINARY"), "实际受理模式不一致")
    queued = services.sql("SELECT COUNT(*) FROM train12306_business.queued_order_request WHERE status='ACCEPTED';")
    require(queued == ("1" if mode == "queued" else "0"), "受理队列回执数量不一致")
    day = op["leg"]["run_date"]
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", day), "意外运行日")
    stock = services.sql("SELECT edz FROM train12306_business.daily_train_ticket WHERE "
                         f"train_code='G1001' AND `start`='北京' AND `end`='上海' AND `date`='{day}';")
    require(int(stock) == 5 - count, "整段库存与订单不一致")
    result = dict(orders=int(orders), tickets=int(tickets), stock=int(stock), admission=provider_mode,
                queue_receipts=int(queued), first_response=first["status"], final=terminal,
                checked_challenges=2 if cancel else 1, duplicate_clicks=2 * (2 if cancel else 1))
    resource = "/agent-api/trips/" + trip["trip_id"]
    fixed = next(s for s in user.call("GET", resource + "/me")["scopes"] if s["id"] == trip["scope_id"])
    require(fixed["fixed_count"] == count, "权威终态没有正确登记为本人已购事实")
    result["fixed_legs"] = fixed["fixed_count"]
    if services.partial_members:
        require(not cancel, "本次局部出票实验不包含取消")
        original = user.call("GET", path)["leg"]
        services.partial_anchor = (user, resource, op["id"], trip["scope_id"])
        other.call("POST", "/member/passenger/save", {"name": "隔离乘客", "idCard": "000000000000000001", "type": "1"})
        second = other.call("POST", op_url, dict(plan_id=plan_id, slot=0))
        require(second["status"] == "NEEDS_ACCESS" and second["id"] != op["id"], "第二成员意图没有隔离")
        _, second_grant = approve(services, other, user, second, recover_prepare=True)
        second_path = "/agent-api/booking-intents/" + second["id"]
        wait(lambda: other.call("GET", second_path)["status"] == "ISSUED", "第二成员未在原号恢复出票", 50)
        authoritative = asyncio.run(BookingClient(services.urls["ticketing-mcp"] + "/mcp").status(second_grant, second["id"]))
        require(authoritative["businessState"] == "ISSUED" and authoritative["orderTerminal"], "第二原单核对不一致")
        require(user.call("GET", path)["leg"] == original, "恢复第二人时改动了第一人已购段")
        for member_user in (user, other):
            mine = next(s for s in member_user.call("GET", resource + "/me")["scopes"] if s["id"] == trip["scope_id"])
            require(mine["fixed_count"] == 1, "局部出票恢复后遗漏已购段")
        orders = services.sql("SELECT COUNT(*) FROM train12306_business.confirm_order;")
        tickets = services.sql("SELECT COUNT(*) FROM train12306_member.ticket;")
        require(orders == tickets == "2" and services.sql("SELECT COUNT(*) FROM train12306_business.booking_operation;") == "2",
                "局部恢复多买或漏买")
        stock = services.sql("SELECT edz FROM train12306_business.daily_train_ticket WHERE "
                             f"train_code='G1001' AND `start`='北京' AND `end`='上海' AND `date`='{day}';")
        require(stock == "3", "第二成员出票后区间库存不符")
        queued = services.sql("SELECT COUNT(*) FROM train12306_business.queued_order_request WHERE status='ACCEPTED';")
        require(queued == ("2" if mode == "queued" else "0"), "局部恢复后队列回执不符")
        result.update(orders=2, tickets=2, stock=3, fixed_legs=2, partial_recovery=services.partial_proof,
                      checked_challenges=2, duplicate_clicks=4, queue_receipts=int(queued))
    return result


def smoke(services, mode=None, *, codex=False, report=None):
    day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
    # 这里只做基础设施就绪检查和测试后审计；业务观测走用户端或 MCP。
    batch = wait(lambda: services.sql("SELECT status FROM train12306_business.timetable_batch_run "
        "WHERE status<>'RUNNING' ORDER BY started_at DESC LIMIT 1;"), "未观测到 Business 自动日批")
    require(batch == "SUCCESS", "Business 模板生成失败：" + batch)
    progress("验证网关、会员登录和只读授权")
    with httpx.Client(base_url=services.urls["gateway"], timeout=115 if codex else 60, trust_env=False) as http:
        require(http.get("/agent-api/trips").status_code == 401, "网关接受了匿名身份")
        group = services.members if services.references else [
            (Member(http, "19900001101"), "北京"), (Member(http, "19900001102"), "天津")]
        group[0][0].call("POST", "/member/test/test", {}, status=404)
        references = None
        if services.references:
            from isolated_reference_sources import ReferenceChecks
            references = ReferenceChecks(services, [u for u, _ in group], codex=codex)
            if report is not None:
                # 即使后续自然语言审核中止，也保留已完成的资料边界检查。
                report["references"] = references.report
        if codex:
            from travel.budget import metered
            with metered(model_limit=0) as probe:
                details = asyncio.run(verify_mcp(services.urls["ticketing-mcp"], group, day))
            details["mcp_probe"] = probe.snapshot()
            details["mcp_probe"].pop("trace")
        else:
            details = asyncio.run(verify_mcp(services.urls["ticketing-mcp"], group, day))
        progress("核对两名会员在 API、Worker 和票务 MCP 间的协商与最终签字")
        trip, plan_id, plan = verify_api(group, day, codex=codex, references=references)
        if references:
            details["references"] = references.after_agreement()
        if codex:
            details["evaluation"] = services.model_report(trip)
        audit = dict(orders=0, tickets=0)
        if mode:
            progress("仅对本轮空实例和测试会员执行：" + mode)
            audit = verify_write(services, group, trip, plan_id, mode)
            if services.use_proxy:
                fault = json.loads((services.root / "ticketing-proxy/metrics.json").read_text())
                # 规划和购票都经此代理，规划9次属于同一分母，不能再相加；独立探针另列。
                require(fault["schema_checks"] == sum(fault["calls"].values())
                        and fault["schema_rejected"] == fault["schema_unavailable"] == fault["unknown_tool_calls"] == 0,
                        "票务调用未被目录Schema完整核对")
                if services.partial_members:
                    require(fault["injected_prepare_failures"] == 1 and fault["checked_failed_prepare"]
                            and fault["submitted_operations"] == 2 and fault["calls"]["submit_booking"] == 2,
                            "局部恢复没有按两个原操作号执行")
                else:
                    require(fault["dropped_submit_replies"] == 1 and fault["submitted_operations"] == 1
                            and fault["checked_original"], "回包丢失未实际注入或原号没有核清")
                audit["transport_fault"] = fault
                if services.crash_submit:
                    require(fault["calls"]["submit_booking"] == 1, "API 恢复后重复提交了购买")
                    audit["process_fault"] = services.restart_proof
        require(services.healthy(), "服务进程中断")
    if not mode:
        for table in ("business.confirm_order", "business.booking_operation", "member.ticket"):
            require(services.sql(f"SELECT COUNT(*) FROM train12306_{table};") == "0", "只读测试出现票务写入")
    return dict(database=services.sql("SELECT VERSION();"), batch=batch, train="G1001", date=day,
                members=2, anonymous_denied=True, other_grant_denied=True, **details, plan=plan, **audit)


def cli_profile():
    from benchmark.audit import workflow_hash
    from travel.common import digest
    from travel.providers import EVAL_EFFORT, EVAL_MODEL
    checked = subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=10)
    version = checked.stdout.strip()
    if checked.returncode or not re.fullmatch(r"codex-cli \d+[.]\d+[.]\d+[-+.A-Za-z0-9]*", version):
        raise ExperimentFailure("CLI_VERSION")
    sources = [Path(__file__).resolve(), Path(__file__).with_name("isolated_reference_sources.py").resolve(),
               Path(__file__).with_name("isolated_mcp_proxy.py").resolve(),
               ROOT / "ai/agents/tests/integration_references.py"]
    return dict(provider="codex", model=EVAL_MODEL, reasoning_effort=EVAL_EFFORT, cli=version,
                workflow_hash=workflow_hash(),
                integration_hash=digest([(str(p.relative_to(ROOT)), p.read_text()) for p in sources]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar-dir", type=Path, help="可选的四个已打包 JAR 的独立快照目录")
    parser.add_argument("--write", choices=("ordinary", "queued", "cancel"),
                      help="仅在新建临时隔离实例中验收普通出票、队列出票或排队取消；默认不购票")
    parser.add_argument("--codex", action="store_true",
                      help="隔离合成规划使用真实 Codex CLI，最多 4 次（启用资料时 6 次）；不自动启用写入")
    parser.add_argument("--references", action="store_true", help="同次联调启用独立 Memo/KB MCP 和合成私人资料")
    parser.add_argument("--drop-submit-response", action="store_true", help="真实提交处理后丢一次回包，必须显式选择 --write")
    parser.add_argument("--crash-api-after-submit", action="store_true", help="真实提交后、结果落库前杀死 API 并恢复原单")
    parser.add_argument("--partial-members", action="store_true", help="首人出票后让第二人准备故障，再按其原号恢复")
    parser.add_argument("--ui-port", type=int, help="以指定空闲回环端口运行浏览器验收，关闭后回收本轮栈")
    parser.add_argument("--ui-seconds", type=int, default=900, help="浏览器会话最长秒数，默认900、最多3600")
    parser.add_argument("--output", type=Path, help="独立结果文件，保留失败且拒绝覆盖")
    parser.add_argument("--child", choices=("api", "worker", "references", "proxy", "ui"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        return agent_child(args.child)
    if (args.codex or args.references) and not args.output:
        parser.error("模型或资料实验须指定新的 --output，以保留首次结果")
    if args.drop_submit_response and (not args.write or not args.output):
        parser.error("丢回包实验须指定 --write 和新的 --output")
    if args.crash_api_after_submit and (args.write not in ("ordinary", "queued") or not args.output):
        parser.error("API 崩溃实验须选择 ordinary/queued 和新的 --output")
    if args.partial_members and (args.write not in ("ordinary", "queued") or not args.output
                                or args.crash_api_after_submit or args.drop_submit_response):
        parser.error("部分出票实验须单独选择 ordinary/queued 和新的 --output")
    if args.ui_port and (not args.references or not args.output or not 1024 <= args.ui_port <= 65535
                         or not 30 <= args.ui_seconds <= 3600):
        parser.error("浏览器验收需 --references、新的 --output、合法端口及有界会话时长")
    # 正常退出、断言失败、Ctrl+C 和终止信号均交给 ExitStack 回收本轮资源。
    def interrupt(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupt)
    result, root = dict(passed=False, mode=args.write or "readonly", model_enabled=args.codex,
                        references_enabled=args.references), None
    with ExitStack() as recording:
        out = None
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            try:
                out = recording.enter_context(args.output.open("x", encoding="utf-8"))
            except OSError:
                raise SystemExit("无法创建结果文件，请指定不存在的路径") from None
        try:
            if args.codex:
                result["profile"] = cli_profile()
            with isolated(jars=args.jar_dir.resolve() if args.jar_dir else None, queued=args.write == "queued",
                          booking=bool(args.write), cancel_window=args.write == "cancel", codex=args.codex,
                          references=args.references,
                          drop_submit=args.drop_submit_response,
                          crash_submit=args.crash_api_after_submit,
                          partial_members=args.partial_members,
                          ui_port=args.ui_port,
                          report=result) as services:
                root = services.root
                if args.ui_port:
                    ui = services.start_ui(args.ui_port)
                    print("UI_READY " + json.dumps(ui), flush=True)
                    deadline = time.monotonic() + args.ui_seconds
                    while not (services.root / "ui/finish").exists() and time.monotonic() < deadline:
                        require(services.healthy(), "浏览器会话依赖退出")
                        time.sleep(.25)
                    result.update(browser_session=True, ui_port=args.ui_port, automatic_verdict=False)
                else:
                    result.update(smoke(services, args.write, codex=args.codex, report=result))
            result["passed"] = None if args.ui_port else True
        except (Exception, KeyboardInterrupt) as exc:
            # 业务字段诊断均由 ExperimentFailure 白名单生成，其他异常仅记录类别。
            from isolated_reference_sources import ReferenceFailure
            result["error"] = str(exc) if isinstance(exc, (ExperimentFailure, ReferenceFailure)) else type(exc).__name__
        if root is not None:
            result["cleaned"] = not root.exists()
        data = json.dumps(result, ensure_ascii=False)
        if out:
            out.write(data + "\n")
        print(data)
    if result["passed"] is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
