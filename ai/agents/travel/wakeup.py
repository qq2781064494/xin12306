"""同机 API 和 Worker 间的非阻塞提示。没有提示也能按数据库时钟扫描。"""

import asyncio
import os
import stat
import tempfile
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from .common import digest


def local_pipe(url):
    # 正式进程的工作目录不必相同；按操作系统用户和逻辑库区分，不把账号口令写进文件名。
    if hasattr(os, "mkfifo"):
        folder = Path(tempfile.gettempdir()) / f"xin-agent-{os.getuid()}"
        return folder / digest([url.host, url.port, url.database])[:24]


@contextmanager
def _open(path, flags):
    # 只打开本人私有目录内的命名管道。没有读端时写打开立即失败，不阻塞 API。
    folder = path.parent.lstat()
    if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.getuid() or folder.st_mode & 0o077:
        raise PermissionError
    if flags == os.O_RDWR:
        with suppress(FileExistsError):
            os.mkfifo(path, 0o600)
    fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError
        yield fd
    finally:
        os.close(fd)


def notify(path):
    # 满管道已有提示。进程不在本机、刚退出或未启动时也不改变事务成功结果。
    if path is not None:
        with suppress(OSError):
            with _open(path, os.O_WRONLY) as fd:
                os.write(fd, b".")


@contextmanager
def listen(path):
    loop, ready = asyncio.get_running_loop(), asyncio.Event()
    with ExitStack() as cleanup:
        if path is not None:
            with suppress(OSError, NotImplementedError):
                path.parent.mkdir(mode=0o700, exist_ok=True)
                # 读写打开避免空闲时反复收到 EOF；多进程抢读时允许另一个先取走。
                fd = cleanup.enter_context(_open(path, os.O_RDWR))

                def signal():
                    with suppress(BlockingIOError):
                        os.read(fd, 4096)
                        ready.set()

                loop.add_reader(fd, signal)
                cleanup.callback(loop.remove_reader, fd)
        # 不删除同名管道，避免把其他 Worker 与后续提交者分隔到不同的文件上。
        yield ready
