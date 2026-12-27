"""完整故事通过真实用户 API、Worker 和临时库；这里不触发真实模型或外部票务。"""

import asyncio
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from benchmark.e2e import execute, _Recorder, _Story
from benchmark.audit import goal_evidence
from benchmark.__main__ import story_result
from benchmark.fixtures import slot_reply
from travel import replanning
from travel.advisor import context, decision_contract, validate_decision
from travel.common import digest
from travel.interpret import SCHEMA
from travel.providers import ModelReply, evaluation_client
from travel.personal import can_keep_agreement


CASES = json.loads((Path(__file__).resolve().parents[1] / "benchmark/cases/e2e.json").read_text(encoding="utf-8"))


class _Transport:
    """独立的接口替身，只验证给模型的上下文和协议，不加载答案、离线字段或 CLI。"""

    provider, model = "test", "contract"

    def __init__(self, *, missing=False, phantom=False):
        self.calls = []
        self.missing, self.phantom = missing, phantom

    async def complete(self, system, payload, schema):
        self.calls.append(payload)
        if schema == SCHEMA:
            text = payload["text"]
            start = text.split("从")[1].split("出发")[0]
            values = [{"field": "start", "value": start, "quote": start}]
            answer = dict(items=[], unclear=["start"]) if self.missing else dict(items=values, unclear=[])
            answer = slot_reply(answer, text)
        elif decision_contract(schema):
            permitted = [ref for ref in schema["properties"]["option"]["enum"] if ref]
            index = "T999" if self.phantom else next(iter(permitted), "")
            answer = dict(action="PROPOSE" if index else "ASK_USER", option=index, wait_minutes=None,
                          basis="PREFERENCE" if index else "CONFLICT")
            if "recipient" in schema["properties"]:
                answer["recipient"] = ""
        else:
            raise AssertionError("本场景未授权额外工具")
        return ModelReply(json.dumps(answer), input_tokens=100, cached_input_tokens=20, output_tokens=5)


class _NegotiatingTransport(_Transport):
    """仅根据当前匿名投影选择回应，不读取故事目标或期望值。"""

    def __init__(self, *, wrong_limits=False, wrong_wait=False):
        super().__init__()
        self.wrong_limits, self.wrong_wait = wrong_limits, wrong_wait

    async def complete(self, system, payload, schema):
        if schema == SCHEMA and "独自最多等" in payload["text"]:
            text = payload["text"]
            values = json.loads((await super().complete(system, payload, schema)).text)
            for key, prefix in (("solo_wait", "独自最多等"), ("accompanied_wait", "有人陪同最多等")):
                amount = text.split(prefix)[1].split("分钟")[0]
                # 漏掉的 30 分钟恰好等于表单默认值，单查最终计划将漏判这类错误。
                if not self.wrong_limits or key != "accompanied_wait":
                    values["slots"][key] = dict(state="VALUE", value=int(amount), quote=amount + "分钟")
            return ModelReply(json.dumps(values))
        if decision_contract(schema) and any(peer["proposal"] for peer in payload["peers"]):
            for option, times in payload.get("timing", {}).items():
                if option not in schema["properties"]["option"]["enum"] or times["group_gap_minutes"] > payload["max_gap"]:
                    continue
                wait = times["personal_wait_minutes"]
                accepted = any(p["status"] == "ACCEPTED" for p in payload["promises"])
                needs = wait > payload["personal"]["solo_wait"] and not accepted
                action = "PROPOSE" if accepted or payload["own_request"] else "COUNTER"
                answer = dict(action="ASK_COMMITMENT" if needs else action, option=option, wait_minutes=wait,
                              basis="COMPANY" if needs else "MEET")
                if "recipient" in schema["properties"]:
                    answer["recipient"] = times["available_peers"][0] if needs else ""
                if self.wrong_wait:
                    answer["wait_minutes"] = 99999
                return ModelReply(json.dumps(answer))
        return await super().complete(system, payload, schema)


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    async def test_market_refresh_keep_claim_binds_the_actual_agreement(self):
        # 真实 E005 首答：库存刷新后引用 T1 却声称 KEEP，实际生效的是 T2，且无人提出改约。
        row = CASES[4]
        with TemporaryDirectory() as folder:
            record = _Recorder(None, row["task"]["budget"])
            story = _Story(folder, row["input"], record)
            try:
                await story.begin(row["input"])
                for i, event in enumerate(row["input"]["events"][:7]):
                    record.event_index = i
                    await story.event(event)
                for _ in range(15):
                    lease = story.store.claim("regression")
                    self.assertIsNotNone(lease)
                    snapshot, now = story.worker.read(lease)
                    scope = snapshot["scopes"][story.sid]
                    ready = all(len(scope["options"].get(m, [])) == 2 and m not in scope["waiting"]
                                for m in scope["participants"])
                    if lease.kind == "solve" and ready:
                        break
                    await story.worker.process(lease)
                else:
                    self.fail("未到达两份新库存都已查询的求解截面")
                packet, _ = context(scope, story.ids["A"], now)
                self.assertEqual(packet["current"], "T2")
                self.assertIsNone(packet["own_request"])
                raw = dict(action="PROPOSE", option="T1", basis="KEEP", wait_minutes=28)
                checked = validate_decision(packet, raw)
                self.assertEqual(checked, dict(raw, option="T2", wait_minutes=0))
                self.assertEqual(raw["option"], "T1")
                # 同一真实业务截面应在进入模型前结束，且不修改已经签署的条款。
                advisor = SimpleNamespace(advise=AsyncMock(side_effect=AssertionError("原约定仍合法不应再调用模型")))
                story.worker.personal.advisor = advisor
                before = digest(scope)
                self.assertTrue(can_keep_agreement(scope, now))
                self.assertEqual(await story.worker.personal.negotiate(snapshot, scope, now, 3), {})
                advisor.advise.assert_not_awaited()
                self.assertEqual(digest(scope), before)
                # 即使变更者没正确标 block，旧路线从最新候选消失也不能复用已达成判断。
                missing = deepcopy(scope)
                a = story.ids["A"]
                missing["options"][a] = missing["options"][a][:1]
                self.assertFalse(can_keep_agreement(missing, now))
                changed = deepcopy(scope)
                changed["choices"][a] = changed["options"][a][0]["id"]
                self.assertFalse(can_keep_agreement(changed, now))
            finally:
                story.store.engine.dispose()

    async def test_cli_mode_is_resolved_without_spending_model_budget(self):
        row = CASES[0]
        client = evaluation_client()
        with patch.object(client, "complete", side_effect=AssertionError("预算耗尽不应调用 CLI")):
            report = await execute(row["input"], client, budget=row["task"]["budget"] | {"model_calls": 0})
        self.assertEqual(report["error"], "MODEL_BUDGET")
        self.assertEqual(report["metrics"]["model_calls"], 0)
        self.assertEqual(report["model"], "gpt-6-luna")

    async def test_isolated_scenarios(self):
        with patch("travel.providers.ModelClient.complete", side_effect=AssertionError("不应发起真实模型调用")):
            for row in CASES:
                with self.subTest(case=row["id"]):
                    limit = row["task"]["budget"]
                    before = digest(row["input"])
                    report = await asyncio.wait_for(execute(row["input"], None, budget=limit), 10)
                    self.assertEqual(before, digest(row["input"]))
                    self.assertEqual(report["mode"], "OFFLINE_SCRIPT")
                    self.assertEqual(report["ticketing"], "SIMULATED")
                    self.assertEqual(report["metrics"]["model_calls"], 0)
                    self.assertLessEqual(report["metrics"]["steps"], limit["steps"])
                    self.assertIsNone(report["error"], report["trace"][-4:])
                    self.assertIn(report["observed"], row["expect"].get("any_of", [row["expect"]]))
                    # 允许记录取消挑战事件名 cancel-proof，但绝不能带回它的凭据字段。
                    for value in ("tmcp_", "access_token", "X-Agent-Assertion", "secret", '"proof":'):
                        self.assertNotIn(value, json.dumps(report))

    async def test_injection_replaces_manual_data_and_counts_real_boundaries(self):
        row, client = deepcopy(CASES[0]), _Transport()
        # 污染离线手填值，证明注入模型必须独立解释文字；失败时也不能靠这些值覆盖结果。
        row["input"]["members"]["A"][1]["start"] = "不存在的站"
        report = await execute(row["input"], client, budget=row["task"]["budget"])
        self.assertIsNone(report["error"])
        self.assertEqual(report["mode"], "INJECTED")
        self.assertEqual(report["observed"], row["expect"])
        self.assertEqual(len(client.calls), 4)
        self.assertEqual(client.calls[0], {"text": row["input"]["members"]["A"][0]})
        self.assertEqual(client.calls[1], {"text": row["input"]["members"]["B"][0]})
        self.assertNotIn("不存在的站", json.dumps(client.calls, ensure_ascii=False))
        for field, expected in dict(input_tokens=400, cached_tokens=80, output_tokens=20, model_calls=4,
                                    mcp_calls=0, simulated_searches=6, rejected=0).items():
            self.assertEqual(report["metrics"][field], expected, field)
        selected = [event for event in report["trace"] if event.get("role") == "decision" and event["matched"]]
        self.assertEqual({event["actor"] for event in selected}, {"A", "B"})

    async def test_clarification_and_budgets_stop_before_search(self):
        row = CASES[0]
        for client, limits, error in (
            (_Transport(missing=True), {}, "NEEDS_CLARIFICATION"),
            (_Transport(), {"model_calls": 1}, "MODEL_BUDGET"),
            (_Transport(), {"steps": 2}, "STEP_BUDGET"),
        ):
            report = await execute(row["input"], client, budget=row["task"]["budget"] | limits)
            self.assertEqual(report["error"], error)
            self.assertEqual(report["metrics"]["mcp_calls"], 0)
            self.assertLessEqual(len(client.calls), 1)
            self.assertFalse(report["observed"])

    async def test_harness_success_cannot_hide_invalid_model_output(self):
        row = CASES[0]
        report = await execute(row["input"], _Transport(phantom=True), budget=row["task"]["budget"])
        self.assertEqual(report["error"], "MODEL_INVALID_RESPONSE")
        self.assertEqual(report["metrics"]["rejected"], 2)
        self.assertEqual(report["observed"], row["expect"])

    async def test_action_requires_matching_actor_target_and_persisted_candidate(self):
        for row, action, target in ((CASES[1], "COUNTER", "A"), (CASES[2], "ASK_COMMITMENT", "C")):
            report = await execute(row["input"], _NegotiatingTransport(), budget=row["task"]["budget"])
            self.assertEqual(report["mode"], "INJECTED")
            self.assertIsNone(report["error"])
            self.assertEqual(report["observed"], row["expect"])
            entries = [e for e in report["trace"] if e.get("role") == "decision" and e.get("action") == action]
            self.assertTrue(any(e["actor"] == "B" and e["matched"] and e["targets"] == [target] for e in entries))
            # 测试替身本身不计为模型实测，再用合成来源单测离线归因。
            self.assertIsNone(goal_evidence(row, report)["model_goal_met"])
            record = dict(report, mode="MODEL")
            self.assertTrue(goal_evidence(row, record)["model_goal_met"])
            failed = dict(record, observed=dict(record["observed"], active_signed=[["A"]]))
            self.assertFalse(goal_evidence(row, failed)["model_goal_met"])
            if action == "ASK_COMMITMENT":
                directed = next(e for e in entries if e.get("requested_target") == target and e["matched"])
                for field in ("requested_target", "recipient"):
                    original = directed[field]
                    directed[field] = "A" if field == "requested_target" else ""
                    self.assertFalse(goal_evidence(row, record)["model_goal_met"])
                    directed[field] = original
            for entry in entries:
                entry["targets"] = ["B"]
            self.assertFalse(goal_evidence(row, record)["model_goal_met"])

    async def test_corrected_wait_and_misread_limits_are_not_raw_decision_success(self):
        for row, fault in ((CASES[1], "wrong_wait"), (CASES[2], "wrong_wait"), (CASES[2], "wrong_limits")):
            with self.subTest(case=row["id"], fault=fault):
                report = await execute(row["input"], _NegotiatingTransport(**{fault: True}), budget=row["task"]["budget"])
                self.assertEqual(report["observed"], row["expect"])
                result = story_result(row, dict(report, mode="MODEL"))
                self.assertTrue(result["model_action_met"])
                self.assertFalse(result["model_goal_met"])
                self.assertEqual(result["system_pass"], fault != "wrong_limits")
                self.assertEqual(result["goal_evidence"], "MANDATE_MISMATCH" if fault == "wrong_limits"
                                 else "DECISION_CORRECTED")

    async def test_stale_message_or_unrelated_promise_never_confers_credit(self):
        # 保留业务上的可行结果，只打乱来源证据。旧消息即使碰巧指向同一候选也不能冒领。
        for row, method, collection, invalid in (
            (CASES[1], "exchange", "messages", {"revision": 0}),
            (CASES[1], "exchange", "messages", {"decision_key": "old"}),
            (CASES[2], "ask", "commitments", {"scope_revision": 0}),
            (CASES[2], "ask", "commitments", {"option": "old"}),
        ):
            original = getattr(replanning, method)

            def stale(tx, trip, scope, *args):
                original(tx, trip, scope, *args)
                values = scope[collection]
                for receipt in values.values() if isinstance(values, dict) else values:
                    receipt.update(invalid)

            with self.subTest(method=method, invalid=invalid), patch.object(replanning, method, stale):
                report = await execute(row["input"], _NegotiatingTransport(), budget=row["task"]["budget"])
                self.assertEqual(report["observed"], row["expect"])
                self.assertFalse(goal_evidence(row, dict(report, mode="MODEL"))["model_goal_met"])
