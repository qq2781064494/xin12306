"""Configuration control tests: no external service, personal files or credentials."""

import json
from pathlib import Path
import runpy
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import yaml
from xin_config import ConfigError, load, project_root
from xin_config.runtime import bootstrap, resolve


class FakeNacos:
    def __init__(self):
        self.documents = {}
        for path in (project_root() / "config/nacos").glob("*/*.yaml"):
            self.documents[path.parent.name, path.name] = yaml.safe_load(path.read_text())
        self.documents["IDENTITY", "member-jwt.yaml"]["auth.jwt-secret"] = "test-only-member-signing-key"
        self.documents["AGENT-IDENTITY", "assertion.yaml"]["agent.assertion-secret"] = "test-only-agent-assertion-key-32-or-more"
        self.documents["AGENT", "credentials.yaml"].update({
            "agent.database.password": "test-agent-database",
            "agent.vault-secret": "test-only-vault-key-with-32-characters"
        })
        self.documents["TICKETING-MCP", "credentials.yaml"]["ticketing.mcp.reference-secret"] = "test-only-reference-signing-key-with-32-characters"
        self.calls = []

    def get_config(self, name, group, **options):
        self.calls.append((group, name, options))
        value = self.documents.get((group, name))
        return yaml.safe_dump(value) if value is not None else None


class ConfigurationTest(unittest.TestCase):
    def test_no_disk_snapshot_and_only_required_groups(self):
        client = FakeNacos()
        snapshot = load("knowledge", client=client)
        self.assertEqual(snapshot.get("kb.retrieval.max-hops"), 2)
        self.assertTrue(all(options["no_snapshot"] for _, _, options in client.calls))
        self.assertNotIn("MEMO", {group for group, _, _ in client.calls})

    def test_shared_references_preserve_types(self):
        values = resolve({"port": 1234, "listener": "${port}", "url": "http://host:${port}"})
        self.assertEqual(values["listener"], 1234)
        self.assertEqual(values["url"], "http://host:1234")

    def test_circular_or_missing_reference_is_rejected(self):
        for values in ({"a":"${a}"}, {"a":"${b}"}):
            with self.assertRaises(ConfigError):
                resolve(values)

    def test_duplicate_sources_are_rejected(self):
        client = FakeNacos()
        client.documents["KNOWLEDGE", "runtime.yaml"]["infra.mysql.host"] = "different-host"
        with self.assertRaises(ConfigError):
            load("knowledge", client=client)

    def test_missing_remote_config_does_not_fallback(self):
        client = FakeNacos()
        del client.documents["KNOWLEDGE", "runtime.yaml"]
        with self.assertRaises(ConfigError):
            load("knowledge", client=client)

    def test_invalid_type_does_not_echo_the_rejected_value(self):
        client = FakeNacos()
        client.documents["KNOWLEDGE", "runtime.yaml"]["kb.cache.mb"] = "sensitive-test-value"
        with self.assertRaises(ConfigError) as failure:
            load("knowledge", client=client)
        self.assertNotIn("sensitive-test-value", str(failure.exception))

    def test_snapshot_cannot_be_mutated_by_consumer(self):
        snapshot = load("knowledge", client=FakeNacos())
        sources = snapshot.get("kb.sources")
        sources[0]["project"] = "changed"
        self.assertEqual(snapshot.get("kb.sources")[0]["project"], "xin12306")
        self.assertNotIn("test-only-member-signing-key", json.dumps(snapshot.describe()))

    def test_unknown_key_is_rejected(self):
        client = FakeNacos()
        client.documents["KNOWLEDGE", "runtime.yaml"]["kb.retrival.budget"] = 4
        with self.assertRaises(ConfigError):
            load("knowledge", client=client)

    def test_memo_and_kb_have_one_protocol_version(self):
        root = project_root()
        memo = (root / "ai/memo/requirements.txt").read_text()
        knowledge = (root / "ai/knowledge-base/requirements-documents.txt").read_text()
        self.assertIn("mcp==1.26.0", memo)
        self.assertIn("mcp==1.26.0", knowledge)

    def test_ticketing_mcp_loads_only_its_own_dependencies(self):
        client = FakeNacos()
        snapshot = load("ticketing-mcp", client=client)
        self.assertEqual(snapshot.get("server.port"), 8005)
        self.assertEqual(snapshot.get("ticketing.mcp.business-url"), "http://127.0.0.1:8008/business")
        groups = {group for group, _, _ in client.calls}
        self.assertEqual(groups, {"SHARED", "IDENTITY", "TICKETING-MCP"})
        self.assertIsNone(snapshot.get("spring.datasource.password"))
        self.assertIsNone(snapshot.get("internal.service-key"))

    def test_ticketing_mcp_rejects_missing_reference_secret(self):
        client = FakeNacos()
        client.documents["TICKETING-MCP", "credentials.yaml"]["ticketing.mcp.reference-secret"] = ""
        with self.assertRaises(ConfigError):
            load("ticketing-mcp", client=client)

    def test_agent_and_worker_read_only_their_own_scopes(self):
        for service in ("agent", "agent-worker"):
            client = FakeNacos()
            snapshot = load(service, client=client)
            groups = {group for group, _, _ in client.calls}
            expected = {"SHARED", "AGENT", "AGENT-IDENTITY"} if service == "agent" else {"SHARED", "AGENT"}
            self.assertEqual(groups, expected)
            self.assertEqual(snapshot.get("agent.port"), 8010)
            self.assertEqual(snapshot.get("agent.database.name"), "xin12306_agent")
            self.assertEqual(snapshot.get("agent.ticketing-url"), "http://127.0.0.1:8005/mcp")
            self.assertFalse(snapshot.get("agent.memo-url") or snapshot.get("agent.kb-url"))
            self.assertIsNone(snapshot.get("auth.jwt-secret"))
            self.assertEqual(bool(snapshot.get("agent.assertion-secret")), service == "agent")
            self.assertNotIn("test-agent-database", json.dumps(snapshot.describe()))

    def test_agent_does_not_fall_back_to_shared_bootstrap_credentials(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {}, clear=True), \
                patch("xin_config.runtime.project_root", return_value=Path(directory)):
            (Path(directory) / ".env.bootstrap.local").write_text(
                "NACOS_SERVER_ADDR=localhost\nNACOS_NAMESPACE=test\nNACOS_USERNAME=test\nNACOS_PASSWORD=test\n")
            for service in ("agent", "agent-worker"):
                with self.assertRaises(ConfigError):
                    bootstrap(service=service)

    def test_agent_and_worker_share_codex_settings_and_preserve_legacy_rules(self):
        client = FakeNacos()
        settings = client.documents["AGENT", "runtime.yaml"]
        for key in ("agent.model.provider", "agent.model.name", "agent.model.timeout-seconds"):
            del settings[key]
        for service in ("agent", "agent-worker"):
            legacy = load(service, client=client)
            self.assertEqual(legacy.get("agent.model.provider"), "off")
            self.assertEqual(legacy.get("agent.model.timeout-seconds"), 60)
        settings.update({"agent.model.provider": "codex", "agent.model.name": "test-model",
                         "agent.model.timeout-seconds": 90})
        for service in ("agent", "agent-worker"):
            snapshot = load(service, client=client)
            self.assertEqual(snapshot.get("agent.model.provider"), "codex")
            self.assertEqual(snapshot.get("agent.model.name"), "test-model")
            self.assertEqual(snapshot.get("agent.model.timeout-seconds"), 90)
        self.assertIsNone(load("gateway", client=client).get("agent.model.name"))

    def test_codex_settings_reject_cli_flags_unknown_provider_and_secrets(self):
        for key, value in (("provider", "other"), ("name", "--untrusted"), ("timeout-seconds", 601),
                           ("api-key", "misplaced-test-key"), ("command", "shell-script")):
            with self.subTest(field=key):
                client = FakeNacos()
                client.documents["AGENT", "runtime.yaml"]["agent.model." + key] = value
                with self.assertRaises(ConfigError) as error:
                    load("agent-worker", client=client)
                self.assertNotIn(str(value), str(error.exception))

    def test_add_agent_upgrades_without_overwriting_codex_selection(self):
        update = runpy.run_path(str(project_root() / "tools/configctl"))["add_agent"]
        bundle = {group + "/" + name: document for (group, name), document in FakeNacos().documents.items()}
        runtime = bundle["AGENT/runtime.yaml"]
        del runtime["agent.model.timeout-seconds"]
        runtime.update({"agent.model.provider": "codex", "agent.model.name": "my-model"})
        update(project_root(), bundle)
        self.assertEqual(runtime["agent.model.timeout-seconds"], 60)
        self.assertEqual(runtime["agent.model.provider"], "codex")
        self.assertEqual(runtime["agent.model.name"], "my-model")

    def test_devctl_checks_codex_without_invoking_it(self):
        script = project_root() / "tools/devctl"
        client = FakeNacos()
        client.documents["AGENT", "runtime.yaml"]["agent.model.provider"] = "codex"
        snapshot = load("agent-worker", client=client)
        with tempfile.TemporaryDirectory() as directory, patch.object(sys, "argv", [
                "devctl", "check", "--services", "agent-worker"]), patch("xin_config.project_root", return_value=Path(directory)), \
                patch("xin_config.load", return_value=snapshot), patch("shutil.which", return_value=None), \
                patch("subprocess.Popen") as process, patch("builtins.print"):
            with self.assertRaises(SystemExit) as done:
                runpy.run_path(str(script), run_name="__main__")
            self.assertEqual(done.exception.code, 1)
            process.assert_not_called()

    def test_agent_rejects_unsafe_credentials_or_invalid_budgets(self):
        for key, value in (("agent.vault-secret", "short"), ("agent.database.user", "root"),
                           ("agent.max-rounds", 0), ("agent.lease-seconds", 12),
                           ("agent.ticketing-url", "http://untrusted/mcp"),
                           ("auth.jwt-secret", "unexpected-membership-key"),
                           ("agent.assertion-secret", "unexpected-worker-signing-key-of-32-bytes")):
            with self.subTest(key=key):
                client = FakeNacos()
                document = "credentials.yaml" if key == "agent.vault-secret" else "runtime.yaml"
                client.documents["AGENT", document][key] = value
                with self.assertRaises(ConfigError):
                    load("agent-worker", client=client)

    def test_gateway_only_proxies_api_and_ticketing_grant(self):
        client = FakeNacos()
        gateway = load("gateway", client=client)
        routes = {route["id"]: route for route in gateway.get("spring.cloud.gateway.routes")}
        self.assertEqual(routes["agent-api"]["uri"], "http://127.0.0.1:8010")
        self.assertEqual(routes["agent-api"]["predicates"], ["Path=/agent-api/**"])
        self.assertEqual(routes["ticketing-auth"]["uri"], "http://127.0.0.1:8005")
        self.assertEqual(routes["ticketing-auth"]["predicates"], ["Path=/ticketing-auth/delegations", "Method=POST"])
        self.assertIn("SetPath=/auth/delegations", routes["ticketing-auth"]["filters"])
        self.assertIsNone(gateway.get("agent.vault-secret"))
        del client.documents["AGENT-IDENTITY", "assertion.yaml"]
        with self.assertRaises(ConfigError):
            load("gateway", client=client)
        # 未配置同行路由的老网关仍可单独启动。
        client.documents["GATEWAY", "runtime.yaml"]["spring.cloud.gateway.routes"] = [routes["member"]]
        self.assertIsNone(load("gateway", client=client).get("agent.assertion-secret"))

    def test_add_agent_preserves_existing_endpoints_and_secret_on_retry(self):
        commands = runpy.run_path(str(project_root() / "tools/configctl"))
        bundle = {group + "/" + name: document for (group, name), document in FakeNacos().documents.items()
                  if not group.startswith("AGENT")}
        routes = bundle["GATEWAY/runtime.yaml"]["spring.cloud.gateway.routes"]
        routes[:] = [{"id": "private", "uri": "lb://custom"}]
        bundle["TICKETING-MCP/runtime.yaml"]["server.port"] = 8150
        shared = bundle["SHARED/infrastructure.yaml"]
        del shared["services.ticketing-mcp.url"]
        commands["add_agent"](project_root(), bundle)
        first = json.dumps(bundle)
        commands["add_agent"](project_root(), bundle)
        self.assertEqual(json.dumps(bundle), first)
        self.assertEqual(shared["services.ticketing-mcp.url"], "http://127.0.0.1:8150")
        self.assertEqual([route["id"] for route in routes], ["private", "agent-api", "ticketing-auth"])
        self.assertNotEqual(bundle["AGENT/credentials.yaml"]["agent.vault-secret"],
                            bundle["AGENT-IDENTITY/assertion.yaml"]["agent.assertion-secret"])
        bridge = bundle["TICKETING-MCP/credentials.yaml"]["ticketing.mcp.booking-bridge-key"]
        self.assertEqual(bridge, bundle["BUSINESS/credentials.yaml"]["orders.booking-intents.bridge-key"])
        self.assertGreaterEqual(len(bridge), 32)
        self.assertNotIn(bridge, bundle["AGENT/credentials.yaml"].values())
        self.assertFalse(bundle["AGENT/runtime.yaml"]["agent.booking-enabled"])
        # 开关不同步或桥接密钥分叉时，不得发布，亦不可用配置更新覆盖现有凭据。
        bundle["AGENT/runtime.yaml"]["agent.booking-enabled"] = True
        with self.assertRaises(ConfigError):
            commands["validate_bundle"](project_root(), bundle)
        bundle["BUSINESS/credentials.yaml"]["orders.booking-intents.bridge-key"] = "z" * 48
        with self.assertRaises(ConfigError):
            commands["add_agent"](project_root(), bundle)

    def test_devctl_worker_does_not_load_gateway_or_start_api(self):
        # 隔离子进程与状态文件，仅验证启动器确实选择独立 Worker 身份和入口。
        script = project_root() / "tools/devctl"
        with tempfile.TemporaryDirectory() as directory, patch.object(sys, "argv", [
                "devctl", "start", "--services", "agent-worker"]), patch("xin_config.project_root", return_value=Path(directory)), \
                patch("xin_config.load") as load_config, patch("xin_config.runtime.bootstrap", return_value={}) as boot, \
                patch("subprocess.Popen") as process, patch("builtins.print"):
            process.return_value.pid = 100
            runpy.run_path(str(script), run_name="__main__")
            load_config.assert_called_once_with("agent-worker")
            boot.assert_called_once_with(service="agent-worker")
            self.assertEqual(process.call_args.args[0][1:], ["-m", "travel", "worker"])
            self.assertEqual(process.call_args.kwargs["cwd"], Path(directory) / "ai/agents")

    def test_devctl_projects_only_public_fields_from_one_gateway_read(self):
        # 所有启动、配置和端口操作均为替身，临时目录隔离进程登记与公开投影。
        script = project_root() / "tools/devctl"
        gateway = {"services.admin.port": 9002, "services.web.port": 9001, "private": "server-only"}
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(sys, "argv", ["devctl", "start", "--services", "frontend,ticketing"]),
              patch("xin_config.project_root", return_value=Path(directory)),
              patch("xin_config.load", side_effect=lambda name: gateway if name == "gateway" else {}) as read,
              patch("xin_config.runtime.bootstrap", side_effect=lambda service: {"NACOS_USERNAME": service}),
              patch("socket.socket"), patch("subprocess.Popen") as spawn, patch("builtins.print")):
            spawn.return_value.pid = 123
            runpy.run_path(str(script), run_name="__main__")
            names = ["member", "business", "batch", "gateway"]
            self.assertCountEqual([call.args[0] for call in read.call_args_list], names)
            envs = [call.kwargs["env"] for call in spawn.call_args_list]
            self.assertEqual([env.get("NACOS_USERNAME") for env in envs], [*names, None, None])
            public = json.loads((Path(directory) / "config/local/public.json").read_text())
            self.assertEqual(public, dict(adminPort=9002, webPort=9001, gatewayUrl=None,
                                          knowledgeUrl=None, memoUrl=None))

    def test_devctl_reports_first_service_error_before_starting_any_process(self):
        # 让后启动的服务先失败；并行只改变等待时间，用户仍看到原启动顺序的首个错误。
        script = project_root() / "tools/devctl"
        later_failed = Event()

        def read(name):
            if name == "member":
                self.assertTrue(later_failed.wait(3))
                raise ConfigError("member failed")
            if name == "business":
                later_failed.set()
                raise ConfigError("business failed")
            return {}

        with (tempfile.TemporaryDirectory() as directory,
              patch.object(sys, "argv", ["devctl", "start", "--services", "ticketing,frontend"]),
              patch("xin_config.project_root", return_value=Path(directory)),
              patch("xin_config.load", side_effect=read), patch("xin_config.runtime.bootstrap", return_value={}),
              patch("socket.socket") as listener, patch("subprocess.Popen") as spawn, patch("builtins.print") as output):
            with self.assertRaises(SystemExit):
                runpy.run_path(str(script), run_name="__main__")
            output.assert_called_once_with("member failed", file=sys.stderr)
            spawn.assert_not_called()
            listener.assert_not_called()
            self.assertFalse((Path(directory) / "config/local/public.json").exists())


if __name__ == "__main__":
    unittest.main()
