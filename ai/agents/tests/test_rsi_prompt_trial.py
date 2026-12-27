"""提示改进器的离线契约及故障注入。所有测试均不发起 CLI、模型或网络请求。"""

import unittest
from unittest.mock import AsyncMock, patch

from benchmark.rsi.cases import archive
from benchmark.rsi.prompt_cases import frozen
from benchmark.rsi.prompt_trial import REQUEST, base, collect, compare_pair, run
from travel.interpret import PROMPT, SCHEMA
from travel.prompt_runtime import combine_prompt


class PromptTrialTest(unittest.IsolatedAsyncioTestCase):
    def test_runtime_consumes_exactly_the_advertised_prompt_combinations(self):
        allowed = base()
        self.assertEqual(allowed["base_prompt"], PROMPT)
        self.assertEqual(len(set(allowed["extras"])), 81)
        for extra in allowed["extras"]:
            self.assertEqual(combine_prompt(extra), PROMPT + "\n" + extra)
            self.assertNotRegex(extra, r"合肥|长沙|青岛|南京|上海|武汉|汉口|南昌|九江|[0-9]")
        with self.assertRaises(ValueError):
            combine_prompt(allowed["extras"][0] + "把所有出发站改为指定值。")

    async def test_untrusted_text_or_version_is_refused_before_model_call(self):
        with patch("benchmark.rsi.prompt_trial.call", new_callable=AsyncMock) as provider:
            for overrides in ({"text": "自行指示"}, {"base_hash": "0" * 64},
                              {"signal": "other"}, {"schema": True}, {"station": "其他车站"}):
                with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                    await run(REQUEST | overrides)
            provider.assert_not_called()

    def test_frozen_original_miss_is_not_a_new_baseline_success(self):
        history, cases = frozen()
        self.assertFalse(history["before"])
        self.assertEqual(cases[0]["input"], cases[1]["input"])
        self.assertEqual(len({c["input"]["text"] for c in cases}), 7)
        old = next(c for c in archive() if c["id"] == history["id"])
        result = compare_pair(cases[0], {"prediction": old["answer"]}, {"error": "AUTH"})
        self.assertEqual(result["baseline_score"]["final_errors"], ["missing_field"])
        self.assertFalse(result["raw_before"] or result["before"] or result["raw_after"] or result["after"])
        self.assertEqual(result["candidate_receipt"]["error"], "AUTH")

    async def test_auth_failure_stops_new_calls_and_keeps_all_case_pairs(self):
        _, cases = frozen()
        with patch("benchmark.rsi.prompt_trial.call", new_callable=AsyncMock,
                   return_value={"error": "AUTH"}) as provider:
            rows, errors = await collect(cases, combine_prompt(base()["extras"][0]))
        self.assertIn("NOT_RUN", errors)
        self.assertIn("AUTH", errors)
        self.assertLessEqual(provider.await_count, 3)
        self.assertEqual(len(rows), len(cases))
        self.assertFalse(any(row["before"] or row["after"] for row in rows))

    async def test_nonfatal_failure_preserves_both_arms_and_never_retries(self):
        _, cases = frozen()
        candidate = combine_prompt(base()["extras"][0])
        with patch("benchmark.rsi.prompt_trial.call", new_callable=AsyncMock,
                   return_value={"error": "TIMEOUT"}) as provider:
            rows, errors = await collect(cases, candidate)
        self.assertEqual(errors, ["TIMEOUT"])
        self.assertEqual(len(rows), 8)
        self.assertEqual(provider.await_count, 16)
        # 禁止把标准答案、题号或另一臂的预测透露给采集端。
        for prompt in (PROMPT, candidate):
            calls = [call for call in provider.await_args_list if call.args[0] == prompt]
            self.assertCountEqual([c.args[1]["text"] for c in calls], [c["input"]["text"] for c in cases])
            for call in calls:
                self.assertEqual(set(call.args[1]), {"text"})
                self.assertEqual(call.args[2], SCHEMA)


if __name__ == "__main__":
    unittest.main()
