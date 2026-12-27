#!/usr/bin/env python3
"""仅管理 devctl 登记的本项目 web-dev；重新加载开发代理时不影响 admin 与后端。"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "frontend/web"
CLI = ROOT / "frontend/node_modules/.bin/vue-cli-service"
STATE = ROOT / "runtime/devctl/processes.json"
PUBLIC = ROOT / "config/local/public.json"
PORT = 9000
COMMAND = "vue-cli-service serve --mode development"


class Refuse(RuntimeError):
    """身份不完整或归属有歧义时，拒绝操作。"""


def ensure(ok, message):
    if not ok:
        raise Refuse(message)


def registry():
    # 只读取 devctl 的进程登记，不加载 Nacos、本机绑定或凭据。
    if not STATE.exists() and not STATE.is_symlink():
        return [], None
    meta = STATE.lstat()
    ensure(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid(), "进程登记文件归属异常")
    records = json.loads(STATE.read_text())
    ensure(isinstance(records, list) and all(isinstance(row, dict) and isinstance(row.get("name"), str)
           for row in records), "进程登记格式异常")
    web = [row for row in records if row["name"] == "web"]
    ensure(len(web) <= 1, "有重复的 web 进程登记")
    if web:
        pid = web[0].get("pid")
        ensure(type(pid) is int and pid > 1 and web[0].get("identity") == "web-dev", "web 进程登记无效")
        return records, pid
    return records, None


def inspect_files(*args):
    # macOS lsof 的 -F 输出按 PID 分组。只取监听、用户、进程组、工作目录，不扫描环境变量。
    result = subprocess.run(["/usr/sbin/lsof", "-nP", *args, "-Fpcgun"], capture_output=True, text=True, timeout=5)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return {}
    ensure(result.returncode == 0 and not result.stderr, "无法可靠检查进程或端口归属")
    rows = {}
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            row = rows[int(line[1:])] = {}
        elif line[0] in "cgun":
            ensure(line[0] not in row, "同一进程存在多个监听或目录")
            row[line[0]] = line[1:]
    return rows


def listeners():
    return inspect_files("-iTCP:" + str(PORT), "-sTCP:LISTEN")


def group(pid):
    return inspect_files("-a", "-g", str(pid), "-d", "cwd")


def verify(pid, records):
    """必须同时匹配本项目的 npm 父进程和实际监听 9000 的 Vue 子进程。"""
    ports = listeners()
    ensure(pid and len(ports) == 1, "9000 未被唯一的受管用户端监听")
    child, sock = next(iter(ports.items()))
    ensure(child != pid and sock.get("n") == "127.0.0.1:9000" and sock.get("g") == str(pid)
           and sock.get("u") == str(os.getuid()), "9000 被其他程序占用")
    members = group(pid)
    ensure(set(members) == {pid, child}, "web 进程组包含未知进程或进程已退出")
    ensure(not any(row["name"] != "web" and row.get("pid") in members for row in records),
           "进程登记与其他服务冲突")
    for k, info in members.items():
        ensure(info.get("n") == str(WEB) and info.get("c") == "node" and info.get("u") == str(os.getuid())
               and os.getpgid(k) == pid and os.getsid(k) == pid, "web 用户、路径或会话不符")
    out = subprocess.check_output(["/bin/ps", "-ww", "-p", f"{pid},{child}",
                                   "-o", "pid=,uid=,pgid=,ppid=,command="], text=True, timeout=5)
    rows = {}
    for line in out.splitlines():
        k, uid, pgid, parent, command = line.strip().split(None, 4)
        ensure(int(uid) == os.getuid() and int(pgid) == pid, "进程身份变化")
        rows[int(k)] = (int(parent), command.strip())
    ensure(set(rows) == {pid, child} and rows[pid][1] == "npm run web-dev" and rows[child][0] == pid
           and rows[child][1] == f"node {CLI} serve --mode development", "web 进程命令与本项目不一致")
    return child


def free_port():
    ensure(not listeners(), "9000 已占用，拒绝启动第二个实例")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", PORT))


def save(previous, pid):
    # 与 devctl 使用同一登记格式。只替换 web 项，若其他管理器正在写入则保留它的变动。
    records, current = registry()
    ensure(current == previous, "web 登记已被其他管理器修改")
    updated = [r for r in records if r["name"] != "web"]
    if pid:
        updated.append({"name": "web", "pid": pid, "identity": "web-dev"})
    with tempfile.NamedTemporaryFile("w", dir=STATE.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(updated, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            ensure(registry() == (records, current), "进程登记正在变更")
            os.replace(tmp, STATE)
        finally:
            tmp.unlink(missing_ok=True)


def launch(previous, npm):
    free_port()
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR") if key in os.environ}
    log = STATE.with_name("web.log")
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "ab") as output:
        meta = os.fstat(fd)
        ensure(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and meta.st_nlink == 1, "用户端日志不安全")
        os.fchmod(fd, 0o600)
        process = subprocess.Popen([npm, "run", "web-dev"], cwd=WEB, env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        # Vue 可能在端口竞争时自行选择其他端口，必须等到确认监听者就是本次创建的子进程。
        until = time.monotonic() + 45
        while time.monotonic() < until:
            ensure(process.poll() is None, "web 启动失败，请检查 runtime/devctl/web.log")
            if listeners():
                verify(process.pid, registry()[0])
                save(previous, process.pid)
                print(f"web: 已启动，PID {process.pid}，127.0.0.1:{PORT}")
                return
            time.sleep(0.4)
        raise Refuse("web 启动超时")
    except BaseException:
        # 失败清理限于本次创建且尚未退出的独立会话，不接管监听端口的其他进程。
        if process.poll() is None and os.getpgid(process.pid) == process.pid:
            os.killpg(process.pid, signal.SIGTERM)
        raise


def manage(action):
    config = json.loads(PUBLIC.read_text())
    ensure(config.get("webPort") == PORT and config.get("adminPort") != PORT, "公开配置不是独立的 9000 用户端")
    records, pid = registry()
    running = False
    if pid:
        try:
            os.getpgid(pid)
            running = True
        except ProcessLookupError:
            ensure(not group(pid), "web 父进程已退出，但仍有进程组成员")
    if running:
        child = verify(pid, records)
        if action != "restart":
            print(f"web: 正在运行，PID {pid}，监听进程 {child}，127.0.0.1:{PORT}")
            return
    else:
        ensure(not listeners(), "9000 已被非受管进程占用")
        if action == "status":
            print("web: 未运行")
            return
        ensure(action == "start", "未发现受管用户端，不能重启；如需新建请使用 start")
    npm = shutil.which("npm")
    ensure(npm and CLI.is_file() and json.loads((WEB / "package.json").read_text())["scripts"]["web-dev"] == COMMAND,
           "缺少前端依赖或 web-dev 命令已变化")
    if running:
        # 发送唯一一次 TERM 前重新核对登记、端口、父子关系、会话和项目目录。超时不升级信号。
        ensure(registry() == (records, pid) and verify(pid, records) == child, "web 进程发生变化")
        os.killpg(pid, signal.SIGTERM)
        until = time.monotonic() + 15
        while group(pid) and time.monotonic() < until:
            time.sleep(0.25)
        ensure(not group(pid), "web 未完全停止，不启动第二个实例")
        save(pid, None)
        pid = None
    launch(pid, npm)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "restart", "start"))
    args = parser.parse_args()
    try:
        if args.command == "status":
            manage(args.command)
        else:
            STATE.parent.mkdir(exist_ok=True, parents=True)
            # 使用独立于原子替换目标的目录锁，串行化本脚本的 start/restart。
            lock = os.open(STATE.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                manage(args.command)
            finally:
                os.close(lock)
    except Refuse as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        sys.exit("无法确认配置、进程身份或监听状态，操作已中止")
