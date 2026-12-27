"""本机会员日常同行服务。仅经网关认证，持久化议题与本人委托，不接入票务或模拟会员。"""

import os
from pathlib import Path
import stat

import uvicorn

from .__main__ import migrate
from .api import create_app
from .feedback import private_token
from .live import load_live
from .storage import Store


ROOT = Path(__file__).resolve().parents[3]


def open_store():
    # 固定为仓库忽略的私有运行目录，不使用演示的临时库或正式生产任务库。
    base = ROOT / "runtime"
    directory = base / "daily"
    if base.is_symlink() or directory.is_symlink():
        raise ValueError("本机同行运行目录不能使用符号链接")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_uid != os.getuid():
        raise ValueError("本机同行运行目录必须属于当前用户")
    directory.chmod(0o700)
    path = directory / "trips.db"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("本机同行数据库必须是独立的私有文件")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    store = Store("sqlite:///" + str(path))
    try:
        # Alembic 只做增量迁移，重启不重建或清空历史行程。
        migrate(store)
    except Exception:
        store.engine.dispose()
        raise
    return store


def daily_app(store):
    try:
        secret = private_token(ROOT / "config/local/gprsi-assertion.key")
    except (OSError, ValueError):
        raise ValueError("请配置本机用户独占的同行网关断言密钥文件") from None
    # 会员 ID 仍从短时 X-Agent-Assertion 获取。无有效本机开关时只可手动填写委托。
    return create_app(store, None, None, secret, daily=True, live=load_live())


def main():
    # 仅影响本服务及子进程；新建数据库辅助文件也不向其他本机用户开放。
    os.umask(0o077)
    store = open_store()
    try:
        uvicorn.run(daily_app(store), host="127.0.0.1", port=8010, access_log=False, proxy_headers=False)
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
