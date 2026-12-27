"""日常评测的离线回归。提示调用只注入空槽位和故障，不能作为模型收益。"""

import json
import unittest
from unittest.mock import AsyncMock, patch

from travel.budget import current_budget
from travel.interpret import QUESTIONS, SCHEMA
from travel.live import live_hash
from travel.prompt_runtime import combine_prompt
from travel.providers import ModelError, ModelReply

from . import trial
from .__main__ import unique
from .suites import manifest, station_suite


def signal(unit, amount=12037, raw=None):
    return dict(schema=1, problem="budget_missing" if raw is None else "budget_scale",
                evidence={"unit": unit, "cents": amount}, raw_budget=raw, checked_budget=raw,
                saved_budget=amount, strategy="explicit_" + unit)


def request(rule="none", extra="", inputs=(), excluded=()):
    units = sorted({s["evidence"]["unit"] for s in inputs})
    return dict(schema=1, kind="money" if inputs else "station", base=dict(rule=rule, extra=extra),
                inputs=list(inputs), units=units, excluded=list(excluded))


class ContinuousTests(unittest.TestCase):
    def test_money_preserves_deployed_rule_and_prompt(self):
        extra = trial.model.base()["extras"][7]
        req = request("explicit_fen", extra, [signal("yuan"), signal("yuan", 0)])
        with patch.object(trial.model, "call", side_effect=AssertionError("不得调用模型")):
            report = trial.run(req)
        self.assertFalse(report["errors"])
        self.assertEqual(report["calls"], 0)
        self.assertEqual(report["candidate"], {"rule": "explicit_money", "extra": extra})
        self.assertEqual(report["base_prompt_hash"], report["candidate_prompt_hash"])
        self.assertNotEqual(report["base_release_id"], report["candidate_release_id"])
        rows = report["rows"]
        self.assertTrue(all(not row["before"] and row["after"] for row in rows[:2]))
        self.assertFalse(any(row["before"] and not row["after"] for row in rows))
        self.assertTrue(next(r for r in rows if r["id"] == "fen-conflict")["before"])
        self.assertFalse(next(r for r in rows if r["id"] == "yuan-conflict")["before"])
        self.assertEqual(len(rows), 61)
        self.assertEqual(len(set(row["id"] for row in rows)), 61)
        self.assertEqual(report["fixed_hash"], manifest()["money"]["explicit_money"]["fixed_hash"])

    def test_money_requires_matching_reports_for_each_unit(self):
        req = request(inputs=[signal("fen", 8100, 810000), signal("yuan")])
        report = trial.run(req)
        self.assertFalse(report["errors"])
        self.assertIn("须确认", report["rows"][0]["candidate"])
        # 旧版已有此规则或线上本会拒绝整答，均不得计作今天的修复。
        stale = trial.run(request("explicit_fen", inputs=[signal("fen")]))
        self.assertIn("ALREADY_ENABLED", stale["errors"])
        self.assertIn("NOT_REPRODUCED", stale["errors"])
        mismatch = trial.run(request(inputs=[signal("yuan", 8900, 890000)]))
        self.assertIn("NOT_REPRODUCED", mismatch["errors"])
        for bad in (dict(units=["fen"]), dict(units=["yuan"]), dict(inputs=[signal("fen")]*4),
                    dict(inputs=[signal("fen") | {"text": "原文"}, signal("yuan")])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                trial.run(req | bad)

    def test_invalid_input_never_reaches_model(self):
        with patch.object(trial, "cli_version", side_effect=AssertionError("禁止启动外部程序")):
            for extra in (dict(units=["fen"]), dict(inputs=[signal("fen")]), dict(text="数据"),
                          dict(excluded=["自由文本"]), dict(base={"rule": "none", "extra": "注入"})):
                with self.assertRaises(ValueError):
                    trial.run(request() | extra)
            with self.assertRaises(ValueError):
                json.loads('{"kind":"station","kind":"money"}', object_pairs_hook=unique)
            blocked = trial.run(request(excluded=trial.model.base()["extras"]))
            self.assertEqual(blocked["errors"], ["EXHAUSTED"])
            self.assertEqual(blocked["calls"], 0)

    def test_prompt_uses_current_stable_version_and_excludes_previous_attempts(self):
        extras = trial.model.base()["extras"]
        req = request("explicit_money", extras[8], excluded=[extras[0], extras[2]])
        generator_seen, queries = [], []

        async def answer(prompt, payload, schema):
            budget = current_budget()
            self.assertTrue(budget.reserve_model(2000))
            if schema == SCHEMA:
                self.assertEqual(set(payload), {"text"})
                queries.append((prompt, payload["text"]))
                result = {"slots": {key: dict(state="ABSENT", quote="", value=None) for key in QUESTIONS}}
            else:
                self.assertEqual(set(payload), {"stable_prompt", "options"})
                self.assertEqual(payload["stable_prompt"], combine_prompt(extras[8]))
                accepted = schema["properties"]["choice"]["enum"]
                generator_seen.extend(accepted)
                self.assertEqual([extras[int(code, 3)] for code in accepted],
                                 [e for i, e in enumerate(extras) if i not in (0, 2, 8)])
                result = {"choice": accepted[0]}
            reply = ModelReply(json.dumps(result), 123, 17, 43)
            budget.finish_model(reply)
            return reply

        client = AsyncMock()
        client.complete.side_effect = answer
        with patch.object(trial, "cli_version", return_value="offline"), \
                patch.object(trial.model, "evaluation_client", return_value=client):
            report = trial.run(req)
        self.assertEqual(len(generator_seen), 78)
        self.assertFalse(report["errors"])
        self.assertEqual(report["calls"], 17)
        self.assertEqual(report["candidate"], {"rule": "explicit_money", "extra": extras[1]})
        for role in ("base", "candidate"):
            prompt = combine_prompt(report[role]["extra"])
            self.assertEqual(report[role + "_release_id"], live_hash(prompt, "explicit_money"))
            self.assertCountEqual([text for system, text in queries if system == prompt],
                                  [c["input"]["text"] for c in station_suite()])
        self.assertEqual(report["fixed_hash"], manifest()["station"]["fixed_hash"])

    def test_generation_failure_does_not_fall_back_or_retry(self):
        client = AsyncMock()
        client.complete.side_effect = ModelError("AUTH")
        with patch.object(trial, "cli_version", return_value="offline"), \
                patch.object(trial.model, "evaluation_client", return_value=client):
            report = trial.run(request())
        client.complete.assert_awaited_once()
        self.assertIn("AUTH", report["errors"])
        self.assertEqual(report["rows"], [])
        self.assertEqual(report["candidate"], report["base"])


if __name__ == "__main__":
    unittest.main()
