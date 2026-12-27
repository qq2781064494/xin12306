"""资料联调脚本的离线边界测试；不启动外部服务或真实模型。"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import integration_references as it


class ReferenceSafety(unittest.IsolatedAsyncioTestCase):
    async def test_budget_rejects_private_extras_and_retries_even_after_failure(self):
        calls = {}
        model = it.LimitedModel(calls)
        self.assertEqual((model.model, model.client.reasoning_effort), ("gpt-6-luna", "medium"))
        model.client.complete = AsyncMock(side_effect=it.ModelError("TIMEOUT"))
        for kind in ("memory", "rule"):
            packet = dict(kind=kind, question="合成问题", sources={"S1": "合成内容"}, current={})
            model.allowed[kind] = packet
            with self.assertRaisesRegex(it.ModelError, "UNSAFE_INPUT"):
                await model.complete(it.GUIDE, dict(packet, credential="not-for-model"), it.SCHEMA)
            for expected in ("TIMEOUT", "BUDGET"):
                with self.assertRaisesRegex(it.ModelError, expected):
                    await model.complete(it.GUIDE, packet, it.SCHEMA)
        self.assertEqual(model.client.complete.await_count, 2)
        self.assertEqual([c["status"] for c in calls.values()], ["TIMEOUT", "TIMEOUT"])
        self.assertNotIn("合成内容", str(calls))

    def test_failed_run_is_retained_without_private_text_and_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "first.json"
            argv = ["integration_references.py", "--codex", "--output", str(output)]
            with patch.object(sys, "argv", argv), patch.object(it, "run", side_effect=ValueError("secret-data")) as run, \
                    patch.object(it.signal, "signal"), patch.object(it.logging, "disable"), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    it.main()
                stored = output.read_text()
                self.assertIn("ValueError", stored)
                self.assertNotIn("secret-data", stored)
                with self.assertRaises(SystemExit):
                    it.main()
                self.assertEqual(output.read_text(), stored)
                run.assert_awaited_once()
