"""动作表的补丁、去重、调用预算和失败语义。不向模型供应商发送请求。"""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from benchmark.rsi import prompt_trial as trial
from benchmark.rsi.proposal import propose as propose_unit
from travel.budget import current_budget
from travel.common import digest
from travel.interpret import PROMPT, QUESTIONS, SCHEMA
from travel.prompt_fragments import FRAGMENTS
from travel.providers import ModelReply

from .candidates import MONEY_ACTIONS, propose
from .evaluate import REQUEST, ROOT, manifest, run
from .holdout import frozen


class ActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_patch_applies_to_the_exact_baseline_and_no_model_is_called(self):
        relative = "ai/agents/travel/interpret.py"
        source = (ROOT / "travel/interpret.py").read_text("utf-8")
        with patch("asyncio.create_subprocess_exec", side_effect=AssertionError("禁止联网")), \
                patch.object(trial, "call", side_effect=AssertionError("禁止调用模型")):
            report = await run(REQUEST, offline=True)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["calls"], 0)
        self.assertEqual(set(report["actions"]), set(MONEY_ACTIONS))
        for strategy in MONEY_ACTIONS:
            action = report["actions"][strategy]
            self.assertEqual(len(action["rows"]), 16)
            self.assertEqual({row["group"] for row in action["rows"]}, {"fen", "yuan"})
            self.assertEqual(action["base_hash"], sha256(source.encode()).hexdigest())
            with TemporaryDirectory() as work:
                path = Path(work) / relative
                path.parent.mkdir(parents=True)
                path.write_text(source, "utf-8")
                # 用独立 patch 工具证明可应用，禁止根据测试结果改变合并区段。
                subprocess.run(["patch", "-p1"], cwd=work, input=action["patch"], check=True,
                               text=True, capture_output=True)
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), action["candidate_hash"])
                if strategy == "explicit_money":
                    self.assertEqual(path.read_text("utf-8").count("evidence = budget_evidence(text)"), 1)
                else:
                    self.assertEqual(propose_unit(source, strategy)[1], action["patch"])
        self.assertEqual((ROOT / "travel/interpret.py").read_text("utf-8"), source)
        with self.assertRaises(ValueError):
            propose(source, "arbitrary_edit")

    async def test_no_dynamic_data_or_unpinned_inputs(self):
        exported = manifest()
        self.assertEqual(set(exported), {"suite_hash", "rows"})
        self.assertEqual(len(exported["rows"]), 24)
        for row in exported["rows"]:
            self.assertEqual(set(row), {"id", "group", "family", "split"})
        with patch("asyncio.create_subprocess_exec", side_effect=AssertionError("应先拒绝不合法的请求")):
            for override in [dict(schema=True), dict(group="prompt"), dict(suite_hash="0"*64),
                             dict(experiment="future"), dict(extra="额外提示")]:
                with self.assertRaises(ValueError):
                    await run(REQUEST | override)

    async def test_fixed_count_and_no_answer_in_generation_or_collection(self):
        # 替身只构造空槽位，不读取参考答案；这些结果只用于验证调用边界，不代表真实模型成绩。
        async def invoke(prompt, payload, schema):
            budget = current_budget()
            self.assertTrue(budget.reserve_model(1000))
            if schema == trial.GENERATOR:
                self.assertEqual(payload, {"base_prompt": PROMPT})
                prediction = {key: variants[0] for key, variants in FRAGMENTS.items()}
            else:
                self.assertEqual(schema, SCHEMA)
                self.assertEqual(set(payload), {"text"})
                prediction = {"slots": {k: dict(state="ABSENT", value=None, quote="") for k in QUESTIONS}}
            text = json.dumps(prediction, ensure_ascii=False)
            budget.finish_model(ModelReply(text, 40, 11, 23))
            return dict(input_hash=digest(payload), prompt_hash=trial.sha(prompt), schema_hash=digest(schema),
                        prediction=prediction, response_hash=trial.sha(text), input_tokens=40,
                        output_tokens=11, cached_input_tokens=23)

        with patch("benchmark.optimizer.evaluate.cli_version", return_value="codex-cli 0.0.0"), \
                patch.object(trial, "call", new_callable=AsyncMock, side_effect=invoke) as client:
            report = await run(REQUEST)
        self.assertEqual((report["errors"], report["calls"], client.await_count), ([], 17, 17))
        self.assertEqual(report["usage"]["input_tokens"], 17 * 40)
        self.assertEqual(report["usage"]["output_tokens"], 17 * 11)
        action = report["actions"]["pretrip_access"]
        self.assertEqual(len(action["rows"]), 8)
        inputs = [digest(row["input"]) for row in frozen()["prompt"]]
        # 每份独立输入在两臂各出现一次，单次首答失败也不额外补抽。
        for name, fingerprint in (("baseline", action["base_hash"]), ("candidate", action["candidate_hash"])):
            receipts = [row[name + "_receipt"] for row in action["rows"]]
            self.assertEqual({r["prompt_hash"] for r in receipts}, {fingerprint})
            self.assertCountEqual([r["input_hash"] for r in receipts], inputs)

    async def test_failed_generation_preserves_receipt_and_skips_remaining_calls(self):
        with patch("benchmark.optimizer.evaluate.cli_version", return_value="codex-cli 0.0.0"), \
                patch.object(trial, "call", new_callable=AsyncMock, return_value={"error": "AUTH"}) as client:
            report = await run(REQUEST)
        client.assert_awaited_once()
        self.assertIn("AUTH", report["errors"])
        self.assertIn("INCOMPLETE", report["errors"])
        self.assertEqual(report["actions"]["pretrip_access"]["generator"]["error"], "AUTH")
        self.assertEqual(report["actions"]["pretrip_access"]["rows"], [])


if __name__ == "__main__":
    unittest.main()
