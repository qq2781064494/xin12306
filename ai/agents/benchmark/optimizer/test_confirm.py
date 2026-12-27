"""第二轮确认的离线接口测试。仅故障注入，不生成或保存真实模型成绩。"""

import json
import unittest
from unittest.mock import AsyncMock, patch

from benchmark.rsi import prompt_trial as trial
from travel.budget import current_budget
from travel.common import digest
from travel.interpret import PROMPT, QUESTIONS, SCHEMA
from travel.providers import ModelError, ModelReply

from . import confirm


class ConfirmTests(unittest.IsolatedAsyncioTestCase):
    def test_frozen_inputs_and_labels_never_reach_manifest(self):
        public = confirm.manifest()
        self.assertEqual(len(public["rows"]), 8)
        for item in public["rows"]:
            self.assertEqual(set(item), {"id", "group", "family", "split"})
        modified = confirm.frozen()
        modified[0]["expect"]["fields"].clear()
        with patch.object(confirm, "_cases", return_value=modified), self.assertRaises(ValueError):
            confirm.manifest()

    async def test_refuses_request_before_cli(self):
        with patch.object(confirm, "cli_version", side_effect=AssertionError("不得启动 CLI")):
            for change in ({"schema": True}, {"prompt": "额外提示"}, {"suite_hash": "0"*64}, {"cases": []}):
                with self.assertRaises(ValueError):
                    await confirm.run(confirm.REQUEST | change)

    async def test_one_sample_per_input_and_shared_evidence_for_both_orders(self):
        # 构造全部漏报的契约合法原答，只检查是否共用首答和使用同一份、未修改的基线。
        async def fake(prompt, payload, schema):
            self.assertEqual(prompt, PROMPT)
            self.assertEqual(schema, SCHEMA)
            self.assertEqual(set(payload), {"text"})
            budget = current_budget()
            self.assertTrue(budget.reserve_model(1000))
            slots = {key: dict(state="ABSENT", quote="", value=None) for key in QUESTIONS}
            reply = ModelReply(json.dumps(dict(slots=slots)), 52, 15, 11)
            budget.finish_model(reply)
            return reply

        client = AsyncMock()
        client.complete.side_effect = fake
        with patch.object(confirm, "cli_version", return_value="offline"), \
                patch.object(trial, "evaluation_client", return_value=client):
            report = await confirm.run(confirm.REQUEST)
        self.assertEqual(report["errors"], [])
        self.assertEqual(client.complete.await_count, 8)
        self.assertEqual(report["calls"], 8)
        inputs = [digest(item["input"]) for item in confirm.frozen()]
        self.assertCountEqual([r["receipt"]["input_hash"] for r in report["rows"]], inputs)
        self.assertEqual(len(report["orders"]), 2)
        self.assertEqual(report["orders"][0]["after"], report["orders"][1]["after"])
        self.assertEqual([o["order"][0] for o in report["orders"]], ["fen", "yuan"])
        self.assertEqual([o["total"] for o in report["orders"]], [8, 8])
        self.assertEqual(report["usage"]["input_tokens"], 8*52)
        with self.assertRaises(ValueError):
            confirm.orders(report["rows"][:-1])

    async def test_failures_are_not_retried_or_used_as_evidence(self):
        client = AsyncMock()
        client.complete.side_effect = ModelError("AUTH")
        with patch.object(confirm, "cli_version", return_value="offline"), \
                patch.object(trial, "evaluation_client", return_value=client):
            report = await confirm.run(confirm.REQUEST)
        self.assertIn("AUTH", report["errors"])
        self.assertIn("NOT_RUN", report["errors"])
        self.assertLessEqual(client.complete.await_count, trial.JOBS)
        self.assertEqual(len(report["rows"]), 8)
        self.assertFalse(report["orders"])


if __name__ == "__main__":
    unittest.main()
