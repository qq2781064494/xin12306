"""启动独立 API 或任务进程；本地演示为单独入口，永远不加载服务端凭据。"""

import argparse
import asyncio
from pathlib import Path

import sqlalchemy as sa
import uvicorn
from alembic import command
from alembic.config import Config

from .access import Vault
from .api import create_app
from .booking import BookingExecution
from .booking_client import BookingClient
from .feedback import FeedbackConfig
from .live import load_live
from .mcp_clients import KnowledgeClient, MemoClient, TicketingClient
from .model_config import flags, from_config, local_client
from .storage import Store
from .worker import Worker
from .wakeup import local_pipe


def migrate(store):
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    with store.engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")


def main():
    parser = argparse.ArgumentParser(description="多人协同出行")
    parser.add_argument("role", choices=("api", "worker", "migrate", "demo"))
    parser.add_argument("--port", type=int, default=18010, help="仅限本地演示")
    flags(parser)
    args = parser.parse_args()
    if args.role == "demo":
        from .demo import run
        return run(args.port, local_client(args))
    if args.provider != "off" or args.model:
        parser.error("服务进程只能从 Agent 的 Nacos 配置选择模型")

    from xin_config import configure
    cfg = configure("agent" if args.role == "api" else "agent-worker")
    get = cfg.get
    # 使用 SQLAlchemy URL 对象传递密码，避免 URL 拼接或包含凭证的连接日志。
    url = sa.URL.create("mysql+pymysql", username=get("agent.database.user"),
                        password=get("agent.database.password"), host=get("agent.database.host"),
                        port=get("agent.database.port"), database=get("agent.database.name"),
                        query={"charset": "utf8mb4"})
    store = Store(url, lease_seconds=get("agent.lease-seconds"), wake_path=local_pipe(url))
    if args.role == "migrate":
        return migrate(store)
    if not sa.inspect(store.engine).has_table("agent_work"):
        raise RuntimeError("请先运行 python -m travel migrate")
    tickets = TicketingClient(get("agent.ticketing-url"), timeout=get("agent.timeout-seconds"))
    vault = Vault(get("agent.vault-secret"))
    enabled = get("agent.planning-enabled")
    model = from_config(get)
    executor = BookingExecution(store, BookingClient(get("agent.ticketing-url"), timeout=get("agent.timeout-seconds")),
                                vault, enabled=enabled and get("agent.booking-enabled", False))
    if args.role == "api":
        timeout = get("agent.timeout-seconds")
        # 只有显式配置会员专用 MCP 时才提供一次性读取；旧内部 Memo 不能用来授权。
        memo = MemoClient(get("agent.memo-url"), timeout, subject_bound=True) if get("agent.memo-url") else None
        kb = KnowledgeClient(get("agent.kb-url"), timeout) if get("agent.kb-url") else None
        # 正式 API 从项目私有绑定读取，不依赖 devctl 转发用户 Shell 变量。Worker 永不加载此绑定。
        live = load_live()
        app = create_app(store, tickets, vault, get("agent.assertion-secret"), enabled=enabled, model=model,
                         memo=memo, knowledge=kb, booking=executor, live=live,
                         feedback=None if live else FeedbackConfig.from_env())
        # 邀请码作为 URL 资源标识，关闭默认明文访问日志。
        uvicorn.run(app, host="127.0.0.1", port=get("agent.port"), access_log=False)
    else:
        worker = Worker(store, tickets, vault, max_rounds=get("agent.max-rounds"), enabled=enabled, model=model,
                        booking=executor)
        asyncio.run(worker.serve(get("agent.poll-seconds")))


if __name__ == "__main__":
    main()
