"""仅回放 Codex CLI 的标准输入输出，不依赖真实登录态和 API 额度。"""

import asyncio
import json
import os
import signal
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from travel.providers import ModelClient, ModelError, ModelReply, evaluation_client

SCHEMA = {"type": "object", "properties": {"choice": {"type": "string"}}, "required": ["choice"],
          "additionalProperties": False}
TURN = ("从候选中择一", {"trains": ["G1", "G7"], "note": "私有条件"}, SCHEMA)
ANSWER = '{"choice":"G7"}'


class CodexModel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = [
            dict(type="thread.started", thread_id="sample"),
            dict(type="turn.started"),
            dict(type="item.completed", item={"type": "reasoning", "text": "不应返回"}),
            dict(type="item.completed", item={"type": "agent_message", "text": ANSWER}),
            dict(type="turn.completed", usage={"input_tokens": 420, "cached_input_tokens": 13, "output_tokens": 27}),
        ]
        self.process = Mock(returncode=0, pid=12345)
        self.process.wait = AsyncMock(return_value=0)
        self.process.stdin.drain = AsyncMock()
        self.client = ModelClient()

    async def run_cli(self):
        async def launch(*args, **settings):
            self.args, self.settings = args, settings
            self.schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
            self.process.stdout = asyncio.StreamReader(limit=settings["limit"])
            for event in self.events:
                self.process.stdout.feed_data(json.dumps(event).encode() + b"\n")
            self.process.stdout.feed_eof()
            return self.process

        with patch("travel.providers.asyncio.create_subprocess_exec", side_effect=launch):
            return await self.client.complete(*TURN)

    async def test_schema_secret_isolation_and_actual_usage(self):
        with patch.dict(os.environ, {"AGENT_SECRET": "demo-only", "OPENAI_API_KEY": "private"}):
            reply = await self.run_cli()
        self.assertEqual(reply, ModelReply(ANSWER, 420, 27, 13))
        self.assertNotIn("G7", repr(reply))
        self.assertEqual(self.schema, SCHEMA)
        self.assertEqual(self.args[:2], ("codex", "exec"))
        self.assertEqual(self.args[-1], "-")
        for option in ("read-only", "--ephemeral", "--ignore-user-config", "shell_tool",
                       "plugins", "hooks", "mcp_servers={}", "multi_agent", "computer_use"):
            self.assertIn(option, self.args)
        self.assertNotIn("--model", self.args)
        self.assertNotIn("私有条件", str(self.args))
        self.assertIn("私有条件", self.process.stdin.write.call_args.args[0].decode())
        self.assertNotIn("AGENT_SECRET", self.settings["env"])
        self.assertNotIn("OPENAI_API_KEY", self.settings["env"])
        self.assertTrue(self.settings["start_new_session"])
        self.assertFalse(Path(self.settings["cwd"]).exists())

    async def test_benchmark_never_inherits_account_default_model(self):
        self.client = evaluation_client()
        await self.run_cli()
        self.assertEqual(self.args[self.args.index("--model") + 1], "gpt-6-luna")
        self.assertIn('model_reasoning_effort="medium"', self.args)

    async def test_explicit_model_and_unreported_usage(self):
        self.client = ModelClient("codex", "test-model")
        self.events[-1].pop("usage")
        self.assertEqual(await self.run_cli(), ModelReply(ANSWER))
        self.assertEqual(self.args[self.args.index("--model") + 1], "test-model")
        self.events[-1]["usage"] = dict(input_tokens=-1, output_tokens=True, cached_input_tokens=0)
        self.assertEqual(await self.run_cli(), ModelReply(ANSWER, None, None, 0))

    async def test_cli_does_not_accept_tool_and_kills_early(self):
        self.process.returncode = None
        self.events.insert(1, dict(type="item.started", item={"type": "command_execution"}))
        with patch("travel.providers.os.killpg") as kill:
            with self.assertRaisesRegex(ModelError, "TOOL_CALL"):
                await self.run_cli()
            kill.assert_called_once_with(self.process.pid, signal.SIGKILL)
        self.process.wait.assert_awaited_once()
        self.assertFalse(Path(self.settings["cwd"]).exists())

    async def test_rejects_missing_end_or_invalid_output(self):
        self.events.pop()
        with self.assertRaisesRegex(ModelError, "INVALID_RESPONSE"):
            await self.run_cli()
        self.events.append({"type": "turn.completed"})
        for value in ("", "<think>私有内容</think>", None, "a" * 1048576):
            self.events[-2]["item"]["text"] = value
            with self.assertRaisesRegex(ModelError, "INVALID_RESPONSE"):
                await self.run_cli()

    async def test_error_classification_without_returning_upstream_messages(self):
        self.process.returncode = 1
        self.process.wait.return_value = 1
        for error, expected in (("401 Unauthorized", "AUTH"), ("429 Too Many Requests", "RATE_LIMIT"),
                                ("Invalid schema", "BAD_REQUEST"), ("timed out", "TIMEOUT"),
                                ("503", "UNAVAILABLE")):
            self.events = [dict(type="turn.failed", error=dict(message=error + " 私有正文"))]
            with self.assertRaises(ModelError) as caught:
                await self.run_cli()
            self.assertEqual(str(caught.exception), expected)
        self.events = []
        with self.assertRaisesRegex(ModelError, "UNAVAILABLE"):
            await self.run_cli()

    async def test_reconnected_session_returns_successful_final_turn(self):
        # CLI 自行恢复的临时连接错误不应触发另一次模型请求。
        self.events.insert(2, dict(type="error", message="Reconnecting..."))
        self.assertEqual((await self.run_cli()).text, ANSWER)
        self.process.stdin.write.assert_called_once()

    async def test_timeout_reaps_process_group(self):
        self.process.returncode = None
        self.process.stdin.drain.side_effect = TimeoutError()
        with patch("travel.providers.os.killpg") as kill:
            with self.assertRaisesRegex(ModelError, "TIMEOUT"):
                await self.run_cli()
            kill.assert_called_once_with(self.process.pid, signal.SIGKILL)
            self.process.wait.assert_awaited_once()

    async def test_missing_cli_and_invalid_configuration(self):
        with patch("travel.providers.asyncio.create_subprocess_exec", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(ModelError, "CONFIG"):
                await self.client.complete(*TURN)
        for config in (dict(timeout=0), dict(model="--option"), dict(provider="other"), dict(codex_bin="")):
            with self.assertRaisesRegex(ModelError, "CONFIG"):
                ModelClient(**config)
