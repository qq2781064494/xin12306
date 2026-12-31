"""Load a complete Nacos configuration before initializing service dependencies."""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

_ACTIVE: dict[str, "Snapshot"] = {}
_LOCK = threading.RLock()
_REFERENCE = re.compile(r"\$\{([A-Za-z0-9_.-]+)\}")


class ConfigError(RuntimeError):
    """Deliberately omit upstream exceptions, which can include credentials."""


def project_root() -> Path:
    # Resolve from the installed source location, never from the caller's cwd.
    override = os.environ.get("XIN_PROJECT_ROOT")
    if override:
        return Path(override).resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "config/nacos/manifest.json").is_file():
            return parent
    raise ConfigError("Set XIN_PROJECT_ROOT to the project directory")


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


def _copy(value):
    if isinstance(value, dict) or isinstance(value, MappingProxyType):
        return {k: _copy(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_copy(v) for v in value]
    return value


@dataclass(frozen=True)
class Snapshot:
    service: str
    revision: str
    source: str
    values: Any = field(repr=False)

    def get(self, key, default=None):
        # Return copies so callers cannot mutate the shared request snapshot.
        return _copy(self.values.get(key, default))

    def describe(self):
        # Diagnostics expose provenance and names, never arbitrary setting values.
        return {"service": self.service, "revision": self.revision, "source": self.source,
                "keys": sorted(self.values), "activation": "restart"}


def bootstrap(path: Path | None = None, *, service=None):
    # status/stop 只需要项目路径和进程登记，不加载凭据解析和配置校验依赖。
    from dotenv import dotenv_values

    service_path = project_root() / "config/local" / ("bootstrap-" + service + ".env") if service else None
    # Agent 和 Worker 各用独立的只读身份；缺失时不能回落到默认维护账号。
    isolated = service in ("agent", "agent-worker")
    if path is not None:
        path = Path(path)
    elif service_path and (isolated or service_path.is_file()):
        path = service_path
    else:
        path = project_root() / ".env.bootstrap.local"
    allowed = ("APP_ENV", "NACOS_SERVER_ADDR", "NACOS_NAMESPACE", "NACOS_USERNAME", "NACOS_PASSWORD")
    file_values = dotenv_values(path, interpolate=False) if path.is_file() else {}
    values = {key: os.environ.get(key, file_values.get(key, "")) or "" for key in allowed}
    if isolated and (not values["NACOS_USERNAME"] or not values["NACOS_PASSWORD"]):
        raise ConfigError("Configure dedicated read-only Nacos credentials for " + service)
    if not values["NACOS_SERVER_ADDR"] or not values["NACOS_NAMESPACE"]:
        raise ConfigError("Configure NACOS_SERVER_ADDR and a non-public NACOS_NAMESPACE in .env.bootstrap.local")
    if bool(values["NACOS_USERNAME"]) != bool(values["NACOS_PASSWORD"]):
        raise ConfigError("Nacos username and password must be configured together")
    return values


def nacos_client(settings):
    import logging
    import nacos
    import tempfile
    # The SDK supports failover files even with no_snapshot=True. Give each client
    # an empty temporary failover directory; never silently start from stale disk.
    cache = tempfile.TemporaryDirectory(prefix="xin-nacos-")
    os.chmod(cache.name, 0o700)
    client = nacos.NacosClient(settings["NACOS_SERVER_ADDR"], namespace=settings["NACOS_NAMESPACE"],
        username=settings.get("NACOS_USERNAME") or None, password=settings.get("NACOS_PASSWORD") or None,
        logDir=cache.name, log_level=logging.CRITICAL)
    client.set_options(snapshot_base=cache.name + "/snapshot", failover_base=cache.name + "/failover",
                       no_snapshot=True, default_timeout=5)
    client._xin_temporary_cache = cache
    return client


def resolve(values):
    """Resolve shared endpoints without evaluating expressions or reading arbitrary env vars."""
    def setting(key, stack):
        if key not in values or key in stack:
            raise ConfigError("Missing or circular configuration reference: " + key)
        return visit(values[key], (*stack, key))

    def visit(value, stack):
        if isinstance(value, dict):
            return {k: visit(v, stack) for k, v in value.items()}
        if isinstance(value, list):
            return [visit(v, stack) for v in value]
        if not isinstance(value, str):
            return value
        whole = _REFERENCE.fullmatch(value)
        if whole:
            return setting(whole[1], stack)
        return _REFERENCE.sub(lambda match: str(setting(match[1], stack)), value)

    return {key: setting(key, ()) for key in values}


def gateway_uses_agent(values):
    # 旧网关没有此路由，升级前无需读取新增的敏感组或申请相应的 Nacos ACL。
    routes = values.get("spring.cloud.gateway.routes", [])
    if not isinstance(routes, list) or any(not isinstance(route, dict) for route in routes):
        raise ConfigError("Invalid gateway route configuration")
    return any(route.get("id") == "agent-api" for route in routes)


def load(service: str, *, fixture: Path | None = None, client=None, bootstrap_path=None) -> Snapshot:
    import hashlib
    import yaml
    from jsonschema import Draft202012Validator

    root = project_root()
    manifest = json.loads((root / "config/nacos/manifest.json").read_text())
    if service not in manifest["services"]:
        raise ConfigError("Unknown service configuration")
    if fixture is not None:
        # Fixtures are explicit process-start inputs, never supplied by an HTTP/MCP caller.
        values = yaml.safe_load(Path(fixture).read_text())
        source = "explicit-fixture"
    else:
        client = client or nacos_client(bootstrap(bootstrap_path, service=service))
        values = {}
        for group, data_id in manifest["services"][service]:
            if service == "gateway" and group == "AGENT-IDENTITY" and not gateway_uses_agent(values):
                continue
            try:
                raw = client.get_config(data_id, group, timeout=5, no_snapshot=True)
                if raw is None:
                    raise ConfigError("Missing configuration: " + group + "/" + data_id)
                document = yaml.safe_load(raw)
            except ConfigError:
                raise
            except Exception:
                raise ConfigError("Cannot load configuration: " + group + "/" + data_id) from None
            if not isinstance(document, dict):
                raise ConfigError("Configuration must be a mapping: " + group + "/" + data_id)
            overlap = set(values) & set(document)
            if overlap:
                raise ConfigError("Duplicate configuration keys: " + ", ".join(sorted(overlap)))
            values.update(document)
        source = "nacos"
    if not isinstance(values, dict):
        raise ConfigError("Configuration must be a mapping")
    values = resolve(values)
    if service in ("agent", "agent-worker"):
        # 旧版同行配置不带模型设置，升级时保留原规则流程，避免无意调用本机 CLI。
        values.setdefault("agent.model.provider", "off")
        values.setdefault("agent.model.name", "")
        values.setdefault("agent.model.timeout-seconds", 60)
    schema = json.loads((root / "config/schemas/runtime.json").read_text())
    errors = list(Draft202012Validator(schema).iter_errors(values))
    if errors:
        # Validation messages may contain the rejected secret; report paths only.
        paths = [".".join(map(str, e.absolute_path)) or "<root>" for e in errors]
        raise ConfigError("Invalid configuration fields: " + ", ".join(sorted(set(paths))))
    required = manifest["required"][service]
    if service == "gateway" and gateway_uses_agent(values):
        required.append("agent.assertion-secret")
    if any(key not in values or values[key] in (None, "", "CHANGE_ME") for key in required):
        raise ConfigError("Required settings missing for " + service)
    if service in ("agent", "agent-worker"):
        # 即使有人将其他组的私密字段误放进服务文档或 fixture，也不能让 Agent 接收。
        if any(not key.startswith(("agent.", "infra.", "services.")) for key in values) or (
                service == "agent-worker" and "agent.assertion-secret" in values):
            raise ConfigError("Unexpected configuration scope for " + service)
        if values["agent.lease-seconds"] <= values["agent.timeout-seconds"]:
            raise ConfigError("Agent lease must exceed the MCP timeout")
    if "agent.assertion-secret" in values and values["agent.assertion-secret"] in (
            values.get("auth.jwt-secret"), values.get("agent.vault-secret")):
        raise ConfigError("Agent assertion signing key must be independent")
    encoded = json.dumps(values, sort_keys=True, ensure_ascii=True).encode()
    revision = hashlib.sha256(encoded).hexdigest()[:16]
    return Snapshot(service, revision, source, _freeze(values))


def configure(service, *, fixture=None, client=None, bootstrap_path=None):
    snapshot = load(service, fixture=fixture, client=client, bootstrap_path=bootstrap_path)
    with _LOCK:
        _ACTIVE[service] = snapshot
    return snapshot


def current(service) -> Snapshot | None:
    with _LOCK:
        return _ACTIVE.get(service)
