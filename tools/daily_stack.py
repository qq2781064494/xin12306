"""管理当前用户的四个本机同行服务，不接管 devctl、旧网关或其他进程。

start 默认直接启动；install 安装并启动登录项，之后 start/stop 使用该用户的 launchd 域。
uninstall 仅卸载本脚本安装的登录项。--services 可选 gprsi,gateway,agent,web 的子集。
"""

import argparse
from dataclasses import dataclass
from datetime import datetime
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time


SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
PYTHON = ROOT / ".venv/bin/python"
PRIVATE = ROOT / "runtime/daily/stack"
LOGIN = Path.home() / "Library/LaunchAgents"
PORTS = {"gprsi": 4765, "gateway": 18029, "agent": 8010, "web": 18028}
DOMAIN = f"gui/{os.getuid()}"


class Refuse(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Refuse(reason)


def private_dir():
    # 管理记录独立于 devctl/processes.json。运行目录不得是指向其他位置的链接。
    for folder in (ROOT / "runtime", PRIVATE.parent, PRIVATE):
        folder.mkdir(mode=0o700, exist_ok=True)
        meta = folder.lstat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid(), "运行目录归属异常")
    PRIVATE.chmod(0o700)


def read_owned(path):
    if not path.exists() and not path.is_symlink():
        return None
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o077
            and meta.st_nlink == 1 and meta.st_size <= 65536, "管理文件权限或归属异常")
    return path.read_bytes()


def write_new(path, body):
    # O_EXCL 避免覆盖用户已有的同名 plist、进程收据或符号链接。
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(body)


def tools():
    paths = {}
    for name in ("node", "codex", "java"):
        binary = shutil.which(name)
        require(binary and Path(binary).is_absolute(), f"缺少可用的 {name} 绝对路径")
        paths[name] = Path(binary)
    require(PYTHON.is_file() and os.access(PYTHON, os.X_OK), "缺少项目 Python 环境")
    return paths


def environment(binaries):
    # 只传播运行时所需的路径，不拷贝 Shell 里的代理、数据库、模型、Nacos 和 GPRSI 凭据。
    dirs = [PYTHON.parent, *(p.parent for p in binaries.values()), "/opt/homebrew/bin", "/usr/local/bin",
            "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env = dict(PATH=os.pathsep.join(dict.fromkeys(map(str, dirs))), HOME=str(Path.home()),
               LANG="en_US.UTF-8", PYTHONNOUSERSITE="1")
    java = os.environ.get("JAVA_HOME")
    if java and Path(java).is_absolute() and (Path(java) / "bin/java").is_file():
        env["JAVA_HOME"] = java
    return env


@dataclass(frozen=True)
class Service:
    name: str
    gprsi: Path

    @property
    def port(self):
        return PORTS[self.name]

    @property
    def label(self):
        # 项目目录和 GPRSI 目录共同定义命名空间，其他副本不会匹配这组标签。
        key = sha256(f"{ROOT}\0{self.gprsi}".encode()).hexdigest()[:12]
        return f"local.xin12306.daily.{key}.{self.name}"

    @property
    def plist(self):
        return LOGIN / (self.label + ".plist")

    @property
    def receipt(self):
        return PRIVATE / (self.label + ".json")

    @property
    def target(self):
        return DOMAIN + "/" + self.label

    @property
    def cwd(self):
        return {"gprsi": self.gprsi, "agent": ROOT / "ai/agents"}.get(self.name, ROOT)

    def command(self, binaries):
        if self.name == "gprsi":
            return [str(binaries["node"]), "--use-env-proxy", "--use-system-ca", str(self.gprsi / "dist/cli.js"),
                    "serve", "--port", str(self.port)]
        if self.name == "agent":
            return [str(PYTHON), "-B", "-m", "travel.daily"]
        return [str(PYTHON), "-B", str(ROOT / "tools" / f"daily_{self.name}.py")]

    def wrapper(self, nonce):
        return [str(PYTHON), "-B", str(SCRIPT), "_run", "--gprsi", str(self.gprsi),
                "--services", self.name, "--instance", nonce]

    def definition(self, env):
        # launchd 只运行无密钥的监督入口；不把下游 stdout/stderr 原样写盘。
        return dict(Label=self.label, ProgramArguments=self.wrapper("launchd"),
                    WorkingDirectory=str(self.cwd), EnvironmentVariables=env, RunAtLoad=True,
                    KeepAlive=True, ThrottleInterval=30, ExitTimeOut=20, Umask=0o077,
                    StandardOutPath="/dev/null", StandardErrorPath="/dev/null")

    def preflight(self):
        paths = {
            "gprsi": [self.gprsi / "dist/cli.js", self.gprsi / "dist/ui/index.html",
                      self.gprsi / ".gprsi/catalog.db"],
            "gateway": [ROOT / "tools/daily_gateway.py", ROOT / "backend/gateway/target/dist/gateway.jar",
                        ROOT / "config/local/gprsi-assertion.key"],
            "agent": [ROOT / "ai/agents/travel/daily.py", ROOT / "config/local/gprsi-assertion.key",
                      ROOT / "config/local/gprsi-live.json"],
            "web": [ROOT / "tools/daily_web.py", ROOT / "frontend/web/dist/index.html"],
        }
        require(all(p.is_file() for p in paths[self.name]), self.name + ": 缺少构建产物或本机绑定文件")

    def log(self, detail):
        path = PRIVATE / (self.label + ".log")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1,
                    "日志文件归属异常")
            os.fchmod(fd, 0o600)
            if info.st_size > 1_048_576:
                os.ftruncate(fd, 0)
            stream.write(f"{datetime.now().isoformat(timespec='seconds')} {detail}\n")


def free(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def classify(line):
    # 仅记录白名单诊断类别，原始输出可能有会员请求、环境变量、异常参数和路径。
    for pattern, note in (
        (r"permission denied|operation not permitted", "本机权限或 macOS 隐私授权不足"),
        (r"address already in use|eaddrinuse", "监听端口冲突"),
        (r"module not found|modulenotfounderror|cannot find module", "应用依赖或构建产物缺失"),
        (r"gateway|网关|nacos|会员配置", "请检查网关构建、Java 和本机 Nacos"),
        (r"sqlite|database|migrat|迁移", "请核对数据库权限及迁移"),
        (r"凭据|绑定|密钥", "本机绑定或私有文件不可用"),
        (r"error|exception|traceback", "下游报告运行异常"),
    ):
        if re.search(pattern, line, re.I):
            return note
    return None


def supervise(service):
    """一个监督进程只持有一个子进程，不向任何既有 PID 或其他进程组转发信号。"""
    private_dir()
    if not free(service.port):
        service.log("端口已占用，未启动")
        return 1
    binaries = tools()
    env = environment(binaries)
    if service.name == "gprsi":
        env["GPRSI_HOME"] = str(service.gprsi / ".gprsi")
    child = subprocess.Popen(service.command(binaries), cwd=service.cwd, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
        if child.poll() is None:
            child.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    service.log(f"已启动受管子进程 PID={child.pid} 端口={service.port}")
    seen = set()
    try:
        with child.stdout as stream:
            for raw in iter(lambda: stream.readline(8192), b""):
                note = classify(raw.decode("utf-8", "replace"))
                if note and note not in seen:
                    service.log(note)
                    seen.add(note)
        code = child.wait()
        service.log(f"子进程已退出 code={code}")
        return 0 if stopping else code
    finally:
        if child.poll() is None:
            child.terminate()


def control(*args):
    # print 结果可能包含环境变量，只解析归属和 PID，绝不转发原始输出。
    return subprocess.run(["/bin/launchctl", *args], text=True, capture_output=True, timeout=25)


def launchctl(*args):
    result = control(*args)
    require(result.returncode == 0, f"launchctl {args[0]} 失败，退出码 {result.returncode}")


def installed(service):
    raw = read_owned(service.plist)
    if raw is None:
        return False
    entry = plistlib.loads(raw)
    env = entry.get("EnvironmentVariables") if isinstance(entry, dict) else None
    require(isinstance(env, dict) and set(env) <= {"PATH", "HOME", "JAVA_HOME", "LANG", "PYTHONNOUSERSITE"}
            and entry == service.definition(env), f"{service.name}: 不是本工具管理的登录项")
    return True


def loaded(service):
    result = control("print", service.target)
    if result.returncode:
        require(result.returncode == 113 or "Could not find service" in result.stderr,
                "无法可靠读取本用户的 launchd 状态")
        return False, None
    path = re.search(r"^\s*path = (.+)$", result.stdout, re.M)
    require(path and Path(path[1]) == service.plist and installed(service), "同名登录项不属于此项目")
    found = re.search(r"^\s*pid = (\d+)$", result.stdout, re.M)
    return True, int(found[1]) if found else None


def direct_pid(service):
    raw = read_owned(service.receipt)
    if raw is None:
        return None
    state = json.loads(raw)
    nonce, pid = state["nonce"], state["pid"]
    require(state["label"] == service.label and type(pid) is int and pid > 1
            and re.fullmatch(r"[a-f0-9]{32}", nonce), "启动收据无效")
    try:
        group = os.getpgid(pid)
    except ProcessLookupError:
        return None
    # PID 可能被复用；同时核验用户、独立进程组、项目绝对路径及本次唯一启动标识。
    result = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "uid=", "-o", "command="],
                            text=True, capture_output=True, timeout=5)
    parts = result.stdout.strip().split(maxsplit=1)
    require(group == pid and result.returncode == 0 and len(parts) == 2 and parts[0] == str(os.getuid())
            and parts[1].endswith(" " + " ".join(service.wrapper(nonce)[1:])),
            f"{service.name}: 受管进程身份已变化，拒绝操作")
    return pid


def listener(service, supervisor):
    if not supervisor:
        return False
    result = subprocess.run(["/usr/sbin/lsof", "-nP", f"-iTCP:{service.port}", "-sTCP:LISTEN", "-Fpun"],
                            text=True, capture_output=True, timeout=5)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return False
    fields = result.stdout.splitlines()
    pids = [int(s[1:]) for s in fields if s.startswith("p")]
    require(result.returncode == 0 and len(pids) == 1 and "u" + str(os.getuid()) in fields
            and [s[1:] for s in fields if s.startswith("n")] == [f"127.0.0.1:{service.port}"],
            f"{service.name}: 无法确认唯一监听者")
    parent = subprocess.run(["/bin/ps", "-p", str(pids[0]), "-o", "ppid="], text=True,
                            capture_output=True, timeout=5)
    require(parent.returncode == 0 and parent.stdout.strip() == str(supervisor),
            f"{service.name}: 端口被非受管进程占用")
    return True


def inspect(service):
    auto = installed(service)
    direct = direct_pid(service)
    require(not (auto and direct), "检测到登录项与直接启动重复，拒绝操作")
    active, pid = loaded(service) if auto else (False, direct)
    ready = listener(service, pid)
    return auto, active, pid, ready


def wait_ready(service, process=None):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        if process:
            require(process.poll() is None, f"{service.name}: 进程退出，请检查 {PRIVATE}")
        if inspect(service)[3]:
            return
        time.sleep(0.4)
    raise Refuse(f"{service.name}: 未确认监听，请检查 {PRIVATE} 与 macOS 文件访问权限")


def stop(service, uninstall=False):
    auto = installed(service)
    if auto:
        if loaded(service)[0]:
            launchctl("bootout", service.target)
        if uninstall:
            require(installed(service), "登录项已变化")
            service.plist.unlink()
    elif not uninstall:
        pid = direct_pid(service)
        if pid:
            # 只向核验过身份的监督进程发 TERM。超时不升级信号或按端口杀进程。
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    os.getpgid(pid)
                except ProcessLookupError:
                    break
                time.sleep(0.25)
            else:
                raise Refuse(service.name + ": 停止超时")
        if read_owned(service.receipt) is not None:
            service.receipt.unlink()


def start(service, install, env):
    auto, active, pid, ready = inspect(service)
    if ready:
        return False
    if auto or install:
        created = False
        if not auto:
            LOGIN.mkdir(parents=True, exist_ok=True)
            require(not LOGIN.is_symlink() and LOGIN.stat().st_uid == os.getuid(), "登录项目录归属异常")
            require(not loaded(service)[0], "已有同名 launchd 服务")
            write_new(service.plist, plistlib.dumps(service.definition(env)))
            created = True
        try:
            if not active:
                launchctl("bootstrap", DOMAIN, str(service.plist))
            elif not pid:
                launchctl("kickstart", service.target)
            wait_ready(service)
        except BaseException:
            if created or not active:
                stop(service, uninstall=created)
            raise
        return not active
    require(not pid and free(service.port), f"{service.name}: 进程启动中或端口已占用")
    if read_owned(service.receipt) is not None:
        service.receipt.unlink()
    nonce = secrets.token_hex(16)
    process = subprocess.Popen(service.wrapper(nonce), cwd=service.cwd, env=env, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        body = dict(label=service.label, pid=process.pid, nonce=nonce)
        write_new(service.receipt, json.dumps(body).encode())
        wait_ready(service, process)
    except BaseException:
        if process.poll() is None:
            process.terminate()
        raise
    return True


def manage(action, selected):
    if action in ("stop", "uninstall"):
        for service in reversed(selected):
            stop(service, uninstall=action == "uninstall")
            print(service.name + ": " + ("已卸载本项目登录项" if action == "uninstall" else "已停止"))
        return
    env = environment(tools()) if action != "status" else None
    # 先核验全部请求服务，再做任何启动；端口冲突不能使其他进程被接管或被停止。
    previous = {}
    for service in selected:
        if action != "status":
            service.preflight()
        auto, active, pid, ready = inspect(service)
        previous[service] = auto
        mode = "登录项" if auto else "直接启动"
        state = "运行中" if ready else "非受管占用" if not free(service.port) else "未就绪" if active or pid else "已停止"
        print(f"{service.name}:{service.port} {mode} {state}")
        if action != "status":
            require(state != "非受管占用", f"{service.name}: 端口 {service.port} 已被占用，未接管")
            require(not (action == "install" and not auto and pid), "请先 stop 直接启动的实例再安装登录项")
    if action in ("check", "status"):
        return
    started = []
    try:
        for service in selected:
            if start(service, action == "install", env):
                started.append(service)
            print(f"{service.name}:{service.port} 已确认监听")
    except BaseException:
        # 仅回收这一次新建的实例，绝不停止调用之前已在使用的服务。
        for service in reversed(started):
            stop(service, uninstall=action == "install" and not previous[service])
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "status", "start", "stop", "install", "uninstall", "_run"))
    parser.add_argument("--gprsi", required=True, type=Path)
    parser.add_argument("--services", default=",".join(PORTS))
    parser.add_argument("--instance", help=argparse.SUPPRESS)
    args = parser.parse_args()
    require(args.gprsi.is_absolute(), "--gprsi 必须为项目绝对路径")
    names = args.services.split(",")
    require(set(names) <= PORTS.keys() and len(names) == len(set(names)), "--services 含未知或重复服务")
    selected = [Service(name, args.gprsi.resolve()) for name in PORTS if name in names]
    os.umask(0o077)
    if args.action == "_run":
        require(len(selected) == 1 and re.fullmatch(r"launchd|[a-f0-9]{32}", args.instance or ""), "无效启动标识")
        return supervise(selected[0])
    if args.action in ("status", "check"):
        return manage(args.action, selected)
    private_dir()
    lock = os.open(PRIVATE, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return manage(args.action, selected)
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refuse as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, TypeError, KeyError, plistlib.InvalidFileException, subprocess.SubprocessError):
        sys.exit("无法确认本机工具、服务归属或文件权限，操作已中止")
