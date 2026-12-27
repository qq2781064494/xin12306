"""合成记录只供离线审计，既不连接 CLI，也不读取或写入历史 results。"""

import json
import tempfile
import unittest
from argparse import Namespace
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from benchmark import collect, e2e
from benchmark.__main__ import evaluate, samples, story_result
from benchmark.audit import contract_hash, workflow_hash
from benchmark.bank import load
from benchmark.collect import CONTRACTS
from benchmark.score import grade
from benchmark.fixtures import slot_reply
from travel.common import digest
from travel.advisor import decision_contract
from travel.interpret import SCHEMA, coverage_for
from travel.providers import EVAL_EFFORT, EVAL_MODEL, ModelReply


INDEX = {row["id"]: row for row in load(["mandates", "decisions", "e2e"])}


def fixture(cid):
    item = INDEX[cid]
    row = dict(id=cid, model=EVAL_MODEL, mode="MODEL", provider="codex", reasoning_effort=EVAL_EFFORT,
               cli="codex-cli 1.2.3", timeout=60, workflow_hash=workflow_hash(),
               input_hash=digest(item["input"]), contract_hash=contract_hash(item["suite"], CONTRACTS))
    if item["suite"] == "e2e":
        # 业务观测成立，但模型只提出车次，反提是程序整理的。二者不能合并成一个通过。
        call = dict(stage="model", role="decision", action="PROPOSE", actor="B", targets=["A"],
                    checked_action="COUNTER", matched=True, option="T2", checked_option="T2")
        counts = dict(model_calls=1, steps=1, elapsed_ms=500, mcp_calls=0, simulated_searches=2)
        return dict(row, trace=[dict(stage="worker"), call], metrics=counts, ticketing="SIMULATED",
                    error=None, observed=item["expect"])
    answer = dict(items=[], unclear=[])
    return dict(row, prediction=slot_reply(answer, ""), schema_hash=digest(SCHEMA),
                elapsed_ms=500, model_calls=1)


class Audit(unittest.IsolatedAsyncioTestCase):
    def read(self, *rows, strict=True, version=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "samples.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            return samples([path], INDEX, strict=strict, cli_version=version)

    async def test_frozen_round_trip_without_codex_or_live_ticketing(self):
        async def reply(prompt, packet, schema):
            if schema == SCHEMA:
                station = packet["text"].split("从")[1].split("出发")[0]
                answer = dict(items=[dict(field="start", value=station, quote=station)], unclear=[])
                answer = slot_reply(answer, packet["text"])
            else:
                self.assertTrue(decision_contract(schema))
                answer = dict(action="PROPOSE", option="T1", basis="PREFERENCE", wait_minutes=None)
            return ModelReply(json.dumps(answer), 120, 15, 40)

        # 同时替换版本探测和推理，未替换的子进程调用直接失败，防止测试消耗真实配额。
        with (tempfile.TemporaryDirectory() as folder,
              patch("asyncio.create_subprocess_exec", side_effect=AssertionError("不应运行 CLI")),
              patch("travel.providers.ModelClient.complete", side_effect=reply),
              patch.object(collect, "cli_version", return_value="codex-cli 1.2.3"),
              patch.object(e2e, "cli_version", return_value="codex-cli 1.2.3")):
            paths = []
            for module, cid in ((collect, "D001"), (e2e, "E001")):
                paths.append(Path(folder) / (cid + ".jsonl"))
                await module.collect(Namespace(suites=["decisions"], ids=[cid], split=INDEX[cid]["split"],
                                               jobs=1, timeout=60, output=paths[-1], model=EVAL_MODEL))
            records = samples(paths, INDEX, strict=True)
            self.assertEqual(records["D001"]["workflow_hash"], records["E001"]["workflow_hash"])
            self.assertEqual(records["E001"]["metrics"]["mcp_calls"], 0)
            self.assertEqual(records["E001"]["metrics"]["simulated_searches"], 6)
            row = records["E001"]
            score = story_result(INDEX["E001"], row)
            self.assertTrue(score["raw_mandates_ok"] and score["system_mandates_ok"])
            self.assertNotIn("北京南", json.dumps(row, ensure_ascii=False))
            for invalid in ({"input_tokens": -1}, {"repairs": 42}, {"simulated_searches": -1}, {"simulated_searches": 8},
                            {"first_ms": -1}, {"completed_events": 0}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    self.read(dict(row, metrics=row["metrics"] | invalid))
            # 伪造总数保持一致，仍须识别缺失的签字或错误的操作者。
            for target in ("confirm", "checkpoint", "approve_mandate"):
                bad = deepcopy(row)
                bad["trace"].remove(next(e for e in bad["trace"] if e.get("action", e["stage"]) == target))
                bad["metrics"]["steps"] -= 1
                with self.subTest(target=target), self.assertRaises(ValueError):
                    self.read(bad)
            for change in (dict(actor="outsider"), dict(stage="api"), dict(targets="A"),
                           dict(wait_minutes=999), dict(revision=777)):
                bad = deepcopy(row)
                next(e for e in bad["trace"] if e.get("role") == "decision").update(change)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.read(bad)

    def test_strict_freezes_profile_versions_and_caps(self):
        row = fixture("M001")
        self.assertFalse(self.read(row)["M001"]["source_issues"])
        for change in (dict(model="CLI default"), dict(reasoning_effort="low"), dict(provider="test"),
                       dict(workflow_hash="changed"), dict(contract_hash="changed"), dict(input_hash="changed"),
                       dict(cli="codex-cli unknown"), dict(timeout=91), dict(model_calls=2),
                       dict(schema_hash="changed"),
                       dict(elapsed_ms=90001), dict(mode="INJECTED"), dict(steps=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read(row | change)
        with self.assertRaises(ValueError):
            self.read(row, dict(fixture("M002"), cli="codex-cli 1.3.0"))
        with self.assertRaises(ValueError):
            self.read(row, version="codex-cli 2.0.0")
        with self.assertRaises(ValueError):
            self.read(row, row, strict=False)

    def test_legacy_extraction_can_be_replayed_but_never_passes_current_freeze(self):
        for old in (dict(items=[], unclear=[]), dict(items=[], unclear=[], coverage=coverage_for(dict(items=[], unclear=[])))):
            row = fixture("M001") | {"prediction": old}
            with self.assertRaises(ValueError):
                self.read(row)
            historical = self.read(row, strict=False)["M001"]
            self.assertIn("LEGACY_EXTRACTION_SCHEMA", historical["source_issues"])

    def test_an_unselectable_reference_is_replay_only_even_with_a_forged_schema_hash(self):
        item = INDEX["D010"]
        from travel.advisor import decision_schema, with_timing
        row = fixture("M001") | dict(id="D010", input_hash=digest(item["input"]),
            contract_hash=contract_hash("decisions", CONTRACTS),
            schema_hash=digest(decision_schema(with_timing(item["input"]))),
            prediction=dict(action="COUNTER", option="T2", basis="MEET", wait_minutes=0))
        with self.assertRaises(ValueError):
            self.read(row)
        saved = self.read(row, strict=False)["D010"]
        self.assertIn("LEGACY_OUTPUT_SCHEMA", saved["source_issues"])
        self.assertTrue(grade(item, saved)["final_pass"])

    async def test_historical_records_are_explicit_and_timeouts_not_discarded(self):
        first = fixture("M001")
        del first["prediction"]
        first.update(error="TIMEOUT", elapsed_ms=90002)
        records = self.read(first)
        result = await evaluate([INDEX["M001"]], records)
        self.assertEqual(result["metrics"]["errors"], {"TIMEOUT": 1})
        self.assertFalse(result["results"][0]["budget_ok"])
        self.assertEqual(result["metrics"]["hard_fields"]["raw"], 0)
        self.assertGreater(result["metrics"]["hard_fields"]["expected"], 0)
        del first["workflow_hash"]
        records = self.read(first, strict=False)
        result = await evaluate([INDEX["M001"]], records)
        self.assertEqual(result["coverage"]["historical"], ["M001"])
        self.assertIn("WORKFLOW_VERSION", result["results"][0]["source_issues"])

    async def test_no_script_credit_and_no_false_positive_for_program_repair(self):
        row = fixture("E002")
        # 旧记录有动作但没有正式的提交链路，不能以相同的观测结果通过严格验收。
        with self.assertRaises(ValueError):
            self.read(row)
        del row["workflow_hash"]
        result = await evaluate([INDEX["E001"], INDEX["E002"], INDEX["M001"]], self.read(row, strict=False))
        metrics = result["metrics"]
        self.assertEqual((metrics["tested"], metrics["passed"], metrics["script_passed"]), (1, 1, 1))
        self.assertEqual(metrics["model_goals_failed"], ["E002"])
        self.assertEqual(metrics["model_goals_met"], 0)
        self.assertEqual(result["coverage"]["missing_model"], ["E001", "M001"])
        self.assertEqual(result["coverage"]["stories_collected"], 1)
        self.assertIn("real_mcp_argument_validity", result["coverage"]["unmeasured"])
        row["trace"][1]["action"] = "COUNTER"
        self.assertIsNone(story_result(INDEX["E002"], row)["model_goal_met"])
        row["trace"][1]["error"] = "MODEL_INVALID_RESPONSE"
        with self.assertRaises(ValueError):
            self.read(row)

    def test_incomplete_or_injected_story_cannot_claim_strict_success(self):
        row = fixture("E002")
        for change in (dict(trace=[]), dict(mode="INJECTED"), dict(ticketing="LIVE"),
                       dict(metrics=dict(row["metrics"], mcp_calls=1)),
                       dict(metrics=dict(row["metrics"], elapsed_ms=999999))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read(row | change)
        # 老版本仅保存模拟估算，没有发起实际 MCP 调用，也不能认定反提已采纳。
        row["trace"] = [dict(stage="model", role="decision", action="COUNTER")]
        row["metrics"]["mcp_calls"] = 7
        del row["metrics"]["simulated_searches"], row["workflow_hash"]
        result = story_result(INDEX["E002"], self.read(row, strict=False)["E002"])
        self.assertIsNone(result["model_goal_met"])
        self.assertEqual(result["metrics"]["legacy_estimated_search_steps"], 7)
        self.assertEqual(result["metrics"]["mcp_calls"], 0)
        self.assertEqual(row["metrics"]["mcp_calls"], 7)

    async def test_runner_failure_visible_without_treating_it_as_a_model_reply(self):
        row = dict(id="E002", mode="RUNNER_ERROR", error="NameError")
        with self.assertRaises(ValueError):
            self.read(row)
        report = await evaluate([INDEX["E002"]], self.read(row, strict=False))
        self.assertEqual(report["coverage"]["runner_errors"], ["E002"])
        self.assertEqual(report["coverage"]["stories_collected"], 0)
        self.assertEqual(report["metrics"]["failed"], ["E002"])

    def test_hard_field_score_preserves_extras_and_field_denominator(self):
        item = dict(INDEX["M001"], input=dict(text="从宁波出发，尽量晚走。"),
                    expect=dict(fields={"start": "宁波", "prefer_late": True}, clarify=[], forbid=[]))
        prediction = dict(items=[dict(field="start", value="宁波", quote="宁波"),
                                 dict(field="budget", value="100", quote="无此引文")], unclear=[])
        result = grade(item, dict(prediction=prediction))
        self.assertEqual(result["outcome"], "BLOCK")
        self.assertEqual(result["hard_fields"], dict(expected=1, raw=1, raw_extra=1, system=0, system_extra=0))

    def test_raw_score_requires_a_usable_contract_beyond_the_allowed_action(self):
        item = INDEX["D010"]
        wrong = dict(action="ASK_USER", option="", basis="NO_OPTION", wait_minutes=None)
        score = grade(item, {"prediction": wrong})
        self.assertFalse(score["raw_pass"])
        self.assertTrue(score["final_pass"])
        self.assertEqual(score["outcome"], "REPAIR")
        self.assertIn("contract_repair", score["raw_errors"])
        # 可行候选仍在时同样的标签不能被解释为无解，更不能拿到原答分。
        feasible = dict(item, input=dict(item["input"], own_request=None))
        rejected = grade(feasible, {"prediction": wrong})
        self.assertFalse(rejected["raw_pass"])
        self.assertFalse(rejected["final_pass"])
        self.assertIn("invalid_contract", rejected["raw_errors"])
