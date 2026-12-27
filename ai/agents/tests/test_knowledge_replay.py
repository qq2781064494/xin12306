"""记忆和证据的隔离回放，测试客户端及 Harness，不计作真实模型试验。"""

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.knowledge import replay
from travel.common import digest


class ReferenceReplay(unittest.IsolatedAsyncioTestCase):
    async def test_every_protocol_case_honors_tool_and_disclosure_budgets(self):
        cases = Path(__file__).resolve().parents[1] / "benchmark/cases/knowledge.json"
        with patch("travel.providers.ModelClient.complete", side_effect=AssertionError("不应调用真实模型")):
            for row in json.loads(cases.read_text(encoding="utf-8")):
                with self.subTest(case=row["id"]):
                    before = digest(row["input"])
                    budget = row["task"]["budget"]
                    result = await asyncio.wait_for(replay(row["input"]), budget["seconds"])
                    self.assertEqual(result, row["expect"])
                    self.assertEqual(digest(row["input"]), before)
                    self.assertEqual(result["model_calls"], 0)
                    self.assertEqual(result["mcp_calls"], len(result["tools"]))
                    self.assertLessEqual(result["steps"], budget["steps"])
                    self.assertTrue(set(result["tools"]) <= set(row["task"]["tools"]))
                    self.assertNotIn("credential", result)
                    self.assertNotIn("current", result)
                    self.assertNotIn("texts", result)

    async def test_concurrent_evidence_requests_have_separate_credentials_and_quotas(self):
        # 一次身份不符、一次正常检索和一次纯记忆调用并发，不能共享底层 ASGI 服务或凭据。
        data = dict(kind="rule", subject="405", target="rail", query="工作日", texts=["工作日受理。"])
        memory = dict(kind="memory", subject="406", target="personal", query="座位", texts=["偏好一等座。"])
        refused, accepted, own = await asyncio.gather(
            replay(dict(data, fault="wrong_identity")), replay(data), replay(memory))
        self.assertEqual(refused["error"], "AUTH")
        self.assertEqual(refused["tools"], ["kb_identity"])
        self.assertEqual(accepted["tools"], ["kb_identity", "kb_ask"])
        self.assertEqual((accepted["release"], accepted["sources"]), ("release-1", ["e1"]))
        self.assertEqual(own["tools"], ["memo_memory_search"])
        self.assertEqual(own["sources"], ["1"])
        self.assertEqual(own["status"], "OFF")

    async def test_explicit_false_preference_is_not_missing(self):
        data = dict(kind="memory", subject="701", target="mine", query="出发", texts=["之前偏好晚出发。"],
                    current={"prefer_late": False},
                    inject=[dict(source="S1", field="prefer_late", value="true")])
        outcome = await replay(data)
        self.assertEqual(outcome["selected"], [])
        self.assertEqual(outcome["mode"], "SCHEMA_INJECTION")
        self.assertEqual(outcome["injections"], 1)

    async def test_quote_must_fit_bounded_excerpt_and_suggestion_count(self):
        data = dict(kind="rule", subject="505", target="rules", query="时限",
                    texts=["正文" * 650 + "隐藏段落。", "一。", "二。", "三。", "四。"])
        suggestions = [dict(source=f"S{i}", value=value, field="rule")
                       for i, value in enumerate(("隐藏段落。", "一。", "二。", "三。", "四。"), 1)]
        for selection in (suggestions[:1], suggestions[1:]):
            result = await replay(dict(data, inject=selection))
            self.assertEqual((result["status"], result["selected"]), ("FALLBACK", []))
        result = await replay(dict(data, inject=suggestions[1:4]))
        self.assertEqual([s[0] for s in result["selected"]], ["e2", "e3", "e4"])
