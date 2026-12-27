"""单独的同机会员网关。只读会员验签配置，路由和断言密钥独立于既有服务。"""

import json
import logging
import os
from pathlib import Path
import shutil
import stat
import sys

from xin_config import load, project_root


ROOT = Path(__file__).resolve().parents[1]
JAR = ROOT / "backend/gateway/target/dist/gateway.jar"
KEY = ROOT / "config/local/gprsi-assertion.key"
ORIGINS = [f"http://{host}:{port}" for host in ("127.0.0.1", "localhost") for port in (9000, 18028)]


def _assertion(path):
    # 对打开的描述符核对类型、所有者、权限和行数，拒绝符号链接及会被 Spring 展开的占位符。
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
            raise ValueError("断言密钥文件无效")
        text = stream.read(4097).decode("utf-8").removesuffix("\n")
    if (len(text) < 32 or not text.isprintable() or text != text.strip()
            or "${" in text or "#{" in text):
        raise ValueError("断言密钥格式无效")
    return text


def _settings(member, assertion):
    if (not isinstance(member, str) or len(member) < 16 or member == assertion
            or "${" in member or "#{" in member):
        raise ValueError("会员验签配置无效")
    # 路由名不可更改：项目原 LoginMemberFilter 依据 agent-api 路由核验 JWT、清除来路断言并重新签发。
    return {
        "spring.application.name": "daily-agent-gateway",
        "server.address": "127.0.0.1",
        "server.port": 18029,
        "auth.jwt-secret": member,
        "agent.assertion-secret": assertion,
        "spring.cloud.gateway.routes": [
            {"id": "agent-api", "uri": "http://127.0.0.1:8010", "predicates": ["Path=/agent-api/**"]},
        ],
        "spring.cloud.gateway.globalcors.cors-configurations": {
            "[/**]": {
                "allowedOrigins": ORIGINS,
                "allowedHeaders": ["token", "Content-Type", "Accept", "X-Operation-Id",
                                   "X-Request-Id", "Idempotency-Key"],
                "allowedMethods": ["GET", "POST", "PUT", "OPTIONS"],
                "allowCredentials": True,
            }
        },
        "spring.main.banner-mode": "off",
        "management.endpoints.enabled-by-default": False,
    }


def _launch(java, settings):
    # 不继承原服务环境、Spring 配置、发现和代理设置。配置仅由 JVM 的进程环境读取，不出现在参数中。
    env = {key: os.environ[key] for key in ("LANG", "LC_ALL", "PATH", "JAVA_HOME") if key in os.environ}
    env["SPRING_APPLICATION_JSON"] = json.dumps(settings, ensure_ascii=False, separators=(",", ":"))
    args = [java, "-Xms32m", "-Xmx192m", "-XX:ActiveProcessorCount=2", "-XX:TieredStopAtLevel=1",
            "-XX:ErrorFile=/dev/null", "-Duser.timezone=Asia/Shanghai",
            "-Dspring.cloud.bootstrap.enabled=false", "-Dspring.cloud.nacos.config.enabled=false",
            "-Dspring.cloud.nacos.config.import-check.enabled=false",
            "-Dspring.cloud.nacos.discovery.enabled=false", "-Dspring.cloud.discovery.enabled=false",
            "-Dspring.cloud.nacos.discovery.register-enabled=false",
            "-Dspring.cloud.service-registry.auto-registration.enabled=false",
            "-Dspring.cloud.gateway.discovery.locator.enabled=false", "-Dspring.cloud.sentinel.enabled=false",
            "-Dspring.config.location=optional:classpath:/daily-gateway-no-external-config.yml",
            "-Dorg.springframework.boot.logging.LoggingSystem=none", "-jar", str(JAR)]
    # 禁止将启动环境、请求头和认证失败细节写入日志。exec 保持原 PID，便于进程管理器统一停止。
    with open(os.devnull, "r+b") as sink:
        for fd in (0, 1, 2):
            os.dup2(sink.fileno(), fd)
    os.execve(java, args, env)


def main():
    logging.disable(logging.CRITICAL)
    java = shutil.which("java")
    if sys.argv[1:] or not java or not JAR.is_file() or project_root() != ROOT:
        sys.exit("请检查项目根目录、Java 与已构建的 gateway.jar")
    try:
        # 保留 xin_config.load 的 Nacos 权限和必需项校验，绝不从其他身份、样例或旧缓存兜底。
        assertion = _assertion(KEY)
        member = load("gateway").get("auth.jwt-secret")
        _launch(java, _settings(member, assertion))
    except Exception:
        sys.exit("独立网关启动失败，请检查只读会员配置、断言密钥和 Java 环境")


if __name__ == "__main__":
    main()
