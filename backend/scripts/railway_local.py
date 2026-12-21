#!/usr/bin/env python3
"""Start the packaged local ticketing stack and both frontends, or stop only these processes."""

import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import secrets

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "log" / "railway-local"
STATE = LOG / "processes.json"


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--gateway-port", type=int, default=8008)
    args = parser.parse_args()
    previous = json.loads(STATE.read_text()) if STATE.exists() else []
    if args.stop:
        for process in previous:
            if not alive(process["pid"]):
                continue
            actual = subprocess.check_output(["ps", "-p", str(process["pid"]), "-o", "command="], text=True)
            # Reject a reused PID instead of stopping unrelated user work.
            if not all(part in actual for part in process["identity"]):
                raise ValueError(f"PID {process['pid']} no longer belongs to {process['name']}")
            os.killpg(process["pid"], signal.SIGTERM)
            print(f"Stopped {process['name']}")
        STATE.write_text("[]\n")
        return
    if any(alive(p["pid"]) for p in previous):
        raise ValueError("The railway stack is already running; use --stop before replacing its build")
    ports = [8001, 8002, args.gateway_port, 9000, 9001]
    for port in ports:
        # Preflight all ports before creating any process; never replace an existing server.
        with socket.socket() as sock:
            # Recently stopped Java servers can leave TIME_WAIT connections without a listener.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
    gateway = f"http://localhost:{args.gateway_port}"
    processes = []
    LOG.mkdir(parents=True, exist_ok=True)
    services = [
        ("member", ROOT / "member/target/member-0.0.1-SNAPSHOT.jar", 8001),
        ("business", ROOT / "business/target/dist/business.jar", 8002),
        ("gateway", ROOT / "gateway/target/dist/gateway.jar", args.gateway_port),
    ]
    if not all(jar.exists() for _, jar, _ in services):
        raise ValueError("Build first: sh mvnw -pl business,member,gateway -am package -DskipTests")
    # Generate each credential once so every Java service receives the same signing key.
    service_env = dict(os.environ)
    for key in ("INTERNAL_SERVICE_KEY", "JWT_SECRET"):
        if not service_env.get(key, "").strip():
            service_env[key] = secrets.token_urlsafe(32)
    for name, jar, port in services:
        command = ["java", "-Dfile.encoding=UTF-8", "-Duser.timezone=Asia/Shanghai", "-jar", str(jar),
                   f"--server.port={port}", "--server.address=127.0.0.1",
                   "--spring.cloud.nacos.config.enabled=false",
                   "--spring.cloud.nacos.discovery.ip=127.0.0.1",
                   "--logging.level.root=WARN"]
        with (LOG / f"{name}.log").open("w") as output:
            process = subprocess.Popen(command, cwd=ROOT, env=service_env, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        processes.append(dict(name=name, pid=process.pid, identity=["java", str(jar)]))
        STATE.write_text(json.dumps(processes, indent=2) + "\n")
    # Also strip credentials supplied by the caller from both frontend environments.
    env = dict(os.environ, VUE_APP_SERVER=gateway)
    for key in ("INTERNAL_SERVICE_KEY", "JWT_SECRET", "MYSQL_PWD", "REDIS_PASSWORD"):
        env.pop(key, None)
    for name, script, port in [("web", "web-dev", 9000), ("admin", "admin-dev", 9001)]:
        with (LOG / f"{name}.log").open("w") as output:
            command = ["npm", "run", script, "--", "--host", "127.0.0.1"]
            process = subprocess.Popen(command, cwd=ROOT.parent / "frontend" / name, env=env,
                                       stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        processes.append(dict(name=name, pid=process.pid, identity=["npm", script]))
        STATE.write_text(json.dumps(processes, indent=2) + "\n")
    print(f"User app: http://localhost:9000\nAdmin: http://localhost:9001\nGateway: {gateway}\nLogs: {LOG}")


if __name__ == "__main__":
    main()
