"""离线验证隔离脚本的边界；不拉起 Docker，不执行 CLI，不产生真实评测结果。"""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import isolated_ticketing_smoke as smoke
from travel.advisor import context, INSTRUCTION, decision_schema
from travel.api import Mandate
from travel.interpret import PROMPT, SCHEMA
from travel.negotiation import option
from travel.providers import EVAL_MODEL, ModelError


class CodexBoundaries(unittest.IsolatedAsyncioTestCase):
    def test_browser_origin_is_added_to_both_owned_java_configs_only(self):
        # 不启动 Java；核对真正生成配置，防止只放行网关却仍被 MCP 拒绝。
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as cleanup:
            service = smoke.Services(Path(folder), cleanup)
            service.redis_port, service.mysql_port, service.namesrv_port = 30001, 30002, 30003
            service.urls = {name: "http://127.0.0.1:30000" for name in (*smoke.JARS, "agent")}
            service.reserved = {name: Mock() for name in smoke.JARS}
            for sock in service.reserved.values():
                sock.getsockname.return_value = ("127.0.0.1", 30000)
            generated = {}
            def capture(name, content):
                generated[name] = smoke.yaml.safe_load(content)
                return Path(folder) / name
            with (patch.object(Path, "is_file", return_value=True),
                  patch.object(service, "spawn"), patch.object(service, "private_file", side_effect=capture)):
                service.start_java(None, ui_port=18020)
            gateway = generated["gateway.yaml"]["spring.cloud.gateway.globalcors.cors-configurations"]["[/**]"]
            for origins in (gateway["allowedOriginPatterns"], generated["ticketing-mcp.yaml"]["ticketing.mcp.allowed-origins"]):
                self.assertIn("http://127.0.0.1:18020", origins)
                self.assertIn("http://localhost:9001", origins)
                self.assertNotIn("*", origins)

    def test_real_calls_require_a_new_result_file_before_launch(self):
        with patch.object(sys, "argv", ["smoke", "--codex"]), \
                patch.object(smoke, "isolated") as launch, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                smoke.main()
            launch.assert_not_called()

    def test_model_does_not_enable_write_without_the_explicit_write_flag(self):
        for mode in (None, "ordinary"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                output = Path(folder) / "result.json"
                argv = ["smoke", "--codex", "--output", str(output)] + (["--write", mode] if mode else [])
                with (patch.object(sys, "argv", argv), patch.object(smoke, "isolated") as launch,
                      patch.object(smoke, "cli_profile", return_value={"model": EVAL_MODEL}),
                      patch.object(smoke, "smoke", return_value={"orders": int(bool(mode))}) as run,
                      contextlib.redirect_stdout(io.StringIO())):
                    launch.return_value.__enter__.return_value.root = Path(folder) / "owned-stack"
                    smoke.main()
                    self.assertEqual(launch.call_args.kwargs["booking"], bool(mode))
                    self.assertTrue(launch.call_args.kwargs["codex"])
                    self.assertEqual(run.call_args.args[1], mode)
                    self.assertTrue(json.loads(output.read_text())["passed"])
                    with self.assertRaises(SystemExit):
                        smoke.main()
                    self.assertEqual(launch.call_count, 1)

    def test_failed_experiment_is_preserved_without_upstream_private_details(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "failed.json"
            with (patch.object(sys, "argv", ["smoke", "--codex", "--output", str(output)]),
                  patch.object(smoke, "isolated") as launch,
                  patch.object(smoke, "cli_profile", return_value={"model": EVAL_MODEL}),
                  patch.object(smoke, "smoke", side_effect=ValueError("private-secret")),
                  contextlib.redirect_stdout(io.StringIO())):
                launch.return_value.__enter__.return_value.root = Path(folder) / "owned-stack"
                with self.assertRaises(SystemExit):
                    smoke.main()
            report = output.read_text()
            self.assertIn("ValueError", report)
            self.assertNotIn("private-secret", report)
            self.assertFalse(json.loads(report)["passed"])

    async def test_a_write_capable_topology_does_not_give_the_model_write_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            client = smoke.FixtureModel("worker", Path(folder))
            client.client.complete = AsyncMock(side_effect=AssertionError("非法动作不应调用 CLI"))
            write_schema = {"type": "object", "properties": {"action": {"type": "string", "enum": ["CONFIRM"]}}}
            with self.assertRaisesRegex(ModelError, "UNSAFE_INPUT"):
                await client.complete(INSTRUCTION, {"operation": "purchase"}, write_schema)
            client.client.complete.assert_not_awaited()

    async def test_reference_permission_is_exact_and_failure_cannot_be_retried(self):
        from travel.references import GUIDE, SCHEMA as SOURCE_SCHEMA
        with tempfile.TemporaryDirectory() as folder:
            packet = dict(kind="memory", question="席别偏好", sources={"S1": "合成历史偏好"}, current={})
            (Path(folder) / "reference-allow-memory.json").write_text(json.dumps(packet), encoding="utf-8")
            client = smoke.FixtureModel("api", Path(folder))
            client.client.complete = AsyncMock(side_effect=ModelError("TIMEOUT"))
            for payload, expected in ((dict(packet, credential="private"), "UNSAFE_INPUT"),
                                      (packet, "TIMEOUT"), (packet, "BUDGET")):
                with self.assertRaisesRegex(ModelError, expected):
                    await client.complete(GUIDE, payload, SOURCE_SCHEMA)
            self.assertEqual(client.client.complete.await_count, 1)
            record = (Path(folder) / "model-memory.json").read_text()
            self.assertIn("TIMEOUT", record)
            self.assertNotIn("合成历史偏好", record)

    def test_partial_model_metadata_cannot_report_an_empty_response_as_replied(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as cleanup:
            root = Path(folder)
            (root / "agent").mkdir()
            (root / "agent/model-A.json").write_text("{}")
            (root / "agent/model-memory.json").write_text(json.dumps({"elapsed_ms": 5, "input_tokens": 10,
                                                                       "private": "not-for-report"}))
            service = smoke.Services(root, cleanup)
            records = service.call_records()
            self.assertEqual(records["agent-A"]["status"], "INCOMPLETE")
            self.assertEqual(records["agent-memory"]["status"], "REPLIED")
            self.assertNotIn("not-for-report", str(records))

    def test_structured_summary_keeps_omissions_visible_without_retaining_values_or_quotes(self):
        raw = dict(items=[dict(field="seat_type", value="2", quote="private text"),
                          dict(field="unknown-private", value="secret", quote="private text")],
                   unclear=[], coverage={"transfer": "ABSENT", "seat_type": "VALUE"})
        summary = smoke.model_summary(json.dumps(raw))
        self.assertEqual(summary["extracted_fields"], ["seat_type"])
        self.assertEqual(summary["coverage"]["transfer"], "ABSENT")
        for secret in ("secret", "private", "quote"):
            self.assertNotIn(secret, str(summary))
        typed = smoke.model_summary(json.dumps({"slots": {
            "transfer": {"state": "VALUE", "value": False, "quote": "private text"},
            "budget": {"state": "GROUP", "value": None, "quote": "group private text"}}}))
        self.assertEqual(typed["extracted_fields"], ["transfer"])
        self.assertEqual(typed["unclear_fields"], ["budget"])
        self.assertNotIn("private", str(typed))

    async def test_failure_consumes_the_only_call_for_that_person(self):
        with tempfile.TemporaryDirectory() as folder:
            client = smoke.FixtureModel("api", Path(folder))
            self.assertEqual((client.model, client.client.reasoning_effort), ("gpt-6-luna", "medium"))
            client.client.complete = AsyncMock(side_effect=ModelError("TIMEOUT"))
            text = {"text": smoke.SPEECH["北京"][0]}
            for data, error in ((dict(text, memberId="untrusted"), "UNSAFE_INPUT"),
                                (text, "TIMEOUT"), (text, "BUDGET")):
                with self.assertRaisesRegex(ModelError, error):
                    await client.complete(PROMPT, data, SCHEMA)
            client.client.complete.assert_awaited_once()
            self.assertNotIn(text["text"], (Path(folder) / "model-A.json").read_text())

    def test_real_anonymous_projection_and_extra_private_field(self):
        client = smoke.FixtureModel("worker")
        for start, dep, fare in (("北京", "08:00", 34560), ("天津", "09:02", 30240)):
            leg = dict(train="G1001", start=start, end="上海", seat="2", stock=5, price=fare,
                       run_date="2032-02-01", departure=f"2032-02-01T{dep}:00+08:00",
                       arrival="2032-02-01T12:00:00+08:00", ticket_id="not-for-model")
            _, latest, budget = smoke.SPEECH[start]
            mandate = Mandate(scope_id="a" * 32, revision=0, start=start, share=True,
                               latest=latest, budget=budget).model_dump()
            scope = dict(participants=["self", "peer"], mandates={"self": mandate}, date=leg["run_date"],
                         latest="14:00", max_gap=30, same_train=True, destination="上海",
                         options={"self": [option("self", [leg])]}, active=None, choices={}, commitments={}, fixed={})
            packet, _ = context(scope, "self", 0)
            schema = decision_schema(packet)
            self.assertEqual(client.actor(INSTRUCTION, packet, schema), start)
            packet["options"]["T1"][0]["ticket_id"] = "private"
            self.assertIsNone(client.actor(INSTRUCTION, packet, schema))

    def test_no_unapproved_suggestion_or_fallback(self):
        user = Mock()
        user.call.return_value = dict(model=EVAL_MODEL, fields=dict(start="天津", seat_type="2",
            latest="13:00", budget=35000, transfer=False, share=True), questions=[], status="MODEL")
        with self.assertRaises(RuntimeError):
            smoke.interpreted(user, "/trips/demo", "out", "天津")
        user.call.return_value = dict(member_id="a", scopes=[dict(decision=dict(
            provider="codex", model=EVAL_MODEL, action="PROPOSE", status="FALLBACK", train="G1001"))])
        with self.assertRaises(RuntimeError):
            smoke.private_decision(user, "/trips/demo", {"paths": [{"member_id": "a"}]}, "A")

    def test_failed_review_only_exposes_whitelisted_field_diagnostics(self):
        # 缺站、布尔值写成 0、额外隐私字段和澄清须分别可见，但不能把原值带入报告。
        user = Mock()
        user.call.return_value = dict(model=EVAL_MODEL, fields=dict(seat_type="2", latest="13:00",
            budget=35000, transfer=0, private_key="sensitive"), questions=["private detail"], status="MODEL")
        with self.assertRaises(smoke.ExperimentFailure) as caught:
            smoke.interpreted(user, "/trips/demo", "out", "天津")
        detail = str(caught.exception)
        for label in ("CLARIFICATION", "MISSING_start", "EXTRA_FIELD", "INVALID_transfer"):
            self.assertIn(label, detail)
        for value in ("private", "sensitive", "35000", "天津"):
            self.assertNotIn(value, detail)
        user.call.assert_called_once()

    def test_missing_or_failed_schema_measurements_cannot_pass(self):
        run = dict(model_calls=2, schema_checks=3, schema_rejected=0, tool_errors=0,
                   tool_timeouts=0, rejected=0, mcp_calls=3,
                   tools=["search_direct", "check_offer", "check_group_capacity"])
        self.assertEqual(smoke.worker_metrics([run])["schema_checks"], 3)
        for change in (dict(model_calls=0), dict(schema_checks=0), dict(schema_rejected=1), dict(tool_timeouts=1)):
            with self.assertRaises(RuntimeError):
                smoke.worker_metrics([run | change])
