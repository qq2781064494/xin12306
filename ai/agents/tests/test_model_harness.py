"""使用固定模型答复核对调用边界、校正行为及评测器本身。"""

import json
from copy import deepcopy
import unittest
from unittest.mock import AsyncMock

from benchmark.bank import load
from benchmark.collect import sample
from benchmark.score import grade, inject, review
from benchmark.fixtures import slot_reply
from benchmark.__main__ import evaluate
from travel.advisor import Advisor, InvalidSuggestion, context, decision_schema, validate_decision, with_timing
from travel.evaluation import scenarios
from travel.common import digest, epoch
from travel.interpret import coverage_for, interpret, validate_mandate
from travel.providers import ModelClient, ModelReply
from travel.tool_plan import plan_schema, select_search, validate_plan


def client(answer):
    llm = ModelClient()
    llm.complete = AsyncMock(return_value=ModelReply(json.dumps(answer, ensure_ascii=False), 150, 40, 100))
    return llm


class GuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_certain_conflicts_create_a_rule_todo_without_calling_the_model(self):
        scope = list(scenarios())[1][1]
        llm = client({})
        llm.complete.side_effect = AssertionError("确定性阻断不应调用模型")
        result = await Advisor(llm).advise(scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        self.assertEqual((result["status"], result["action"], result["provider"]), ("RULE", "ASK_USER", "harness"))
        self.assertIsNone(result["option"])
        self.assertEqual(result["attempts"], [])
        llm.complete.assert_not_awaited()

    def test_legacy_uncertain_value_is_withheld_without_losing_other_confirmed_fields(self):
        text = "我从宁波出发，三个人加起来最多600元，个人额度还没确定。"
        answer = dict(items=[dict(field="start", value="宁波", quote="我从宁波出发"),
                             dict(field="budget", value="600", quote="三个人加起来最多600元")], unclear=["budget"])
        answer["coverage"] = coverage_for(answer) | {"budget": "UNCLEAR"}
        result = review("mandates", {"text": text}, answer)
        self.assertEqual(result, dict(fields={"start": "宁波"}, clarify=["budget"]))
        item = dict(suite="mandates", input={"text": text},
                    expect=dict(fields={"start": "宁波"}, clarify=["budget"], forbid=["budget"]))
        self.assertEqual(grade(item, {"prediction": answer})["outcome"], "REPAIR")

    def test_output_references_are_derived_from_facts_and_never_preselect_a_path(self):
        packet, _ = context(next(scenarios())[1], "self", epoch("2031-03-20T10:00:00+08:00"))
        schema = decision_schema(packet)
        self.assertEqual(schema["properties"]["option"]["enum"], ["", "T2"])
        self.assertNotIn("KEEP", schema["properties"]["basis"]["enum"])
        self.assertNotIn("NO_OPTION", schema["properties"]["basis"]["enum"])
        self.assertIn("T1", packet["options"])
        # 篡改可读的核算表不能扩大结构化输出范围。模型仍能交本人决定。
        packet["timing"]["T1"]["conflicts"].clear()
        self.assertEqual(decision_schema(packet), schema)
        packet.update(peers=[dict(peer="P1", proposal=None, current=None)], current=None)
        self.assertEqual(decision_schema(packet)["properties"]["option"]["enum"], ["", "T1", "T2"])

    async def test_typed_slots_are_required_online_and_state_must_match_presence(self):
        legacy = dict(items=[dict(field="start", value="宁波", quote="宁波")], unclear=["budget"])
        text = "宁波出发，预算大概100元。"
        answer = slot_reply(legacy, text)
        llm = client(answer)
        good = await interpret(llm, text)
        self.assertEqual(good.value, dict(fields={"start": "宁波"}, questions=["预算是偏好还是不可超过的金额？"]))
        for key, state in (("budget", "ABSENT"), ("start", "ABSENT"), ("earliest", "VALUE")):
            wrong = deepcopy(answer)
            wrong["slots"][key]["state"] = state
            rejected = await interpret(client(wrong), text)
            self.assertIsNone(rejected.value)
        llm.complete.return_value = ModelReply(json.dumps(legacy))
        self.assertIsNone((await interpret(llm, text)).value)
        self.assertEqual(llm.complete.await_count, 2)

    def test_legacy_explicit_uncertainty_creates_only_a_question_and_is_a_repair(self):
        answer = dict(items=[dict(field="start", value="宁波", quote="宁波")], unclear=[])
        answer["coverage"] = coverage_for(answer) | {"budget": "UNCLEAR"}
        text = "宁波出发，预算大概100元。"
        result = review("mandates", {"text": text}, answer)
        self.assertEqual(result, dict(fields={"start": "宁波"}, clarify=["budget"]))
        # 没有任何明确判断时，不能从金额关键字猜出预算意图。
        empty = dict(answer, coverage=coverage_for(answer))
        self.assertFalse(review("mandates", {"text": text}, empty)["clarify"])

    async def test_zero_false_and_foreign_conditions_have_distinct_typed_states(self):
        text = "宁波出发，只坐直达，独自等0分钟。小陈想晚走。全组上限600元。"
        answer = slot_reply(dict(items=[dict(field=k, value=v, quote=q) for k, v, q in
            (("start", "宁波", "宁波出发"), ("transfer", "false", "只坐直达"),
             ("solo_wait", "0", "独自等0分钟"))], unclear=[]), text)
        answer["slots"]["budget"] = dict(state="GROUP", value=None, quote="全组上限600元")
        answer["slots"]["prefer_late"] = dict(state="OTHER", value=None, quote="小陈想晚走")
        result = await interpret(client(answer), text)
        self.assertEqual(result.status, "MODEL")
        self.assertEqual(result.value["fields"], {"start": "宁波", "transfer": False, "solo_wait": 0})
        self.assertEqual(result.value["questions"], ["预算是偏好还是不可超过的金额？"])
        for field, value in (("transfer", 0), ("budget", "600"), ("prefer_late", True)):
            wrong = deepcopy(answer)
            wrong["slots"][field]["value"] = value
            self.assertIsNone((await interpret(client(wrong), text)).value)

    async def test_typed_extraction_reports_fact_corrections_without_mislabeling_money_conversion(self):
        text = "宁波出发，预算最多100.50元，独自最多等15分钟。"
        raw = dict(items=[dict(field=k, value=v, quote=q) for k, v, q in
            (("start", "宁波", "宁波出发"), ("budget", "100.50", "最多100.50元"),
             ("solo_wait", "15", "独自最多等15分钟"))], unclear=[])
        good = await interpret(client(slot_reply(raw, text)), text)
        self.assertEqual((good.status, good.value["fields"]["budget"]), ("MODEL", 10050))
        wrong = slot_reply(raw, text)
        wrong["slots"]["solo_wait"]["value"] = 0
        fixed = await interpret(client(wrong), text)
        self.assertEqual(fixed.status, "CORRECTED")
        self.assertEqual(fixed.value["fields"], {"start": "宁波", "budget": 10050})
        self.assertEqual(fixed.attempts[0]["repaired"], ["fields", "questions"])

    async def test_conditional_permission_is_not_promoted_to_an_unconditional_transfer(self):
        text = "如果一次中转能节约开支，我才愿意换。一直坐二等座。"
        answer = slot_reply(dict(items=[dict(field="transfer", value="true", quote="我才愿意换"),
                                       dict(field="seat_type", value="2", quote="一直坐二等座")], unclear=[]), text)
        result = await interpret(client(answer), text)
        self.assertEqual(result.status, "CORRECTED")
        self.assertEqual(result.value["fields"], {"seat_type": "2"})
        self.assertEqual(len(result.value["questions"]), 1)
        self.assertIn("换乘", result.value["questions"][0])
        self.assertIn("前提", result.value["questions"][0])
        # “只要”也可表示“只需要”，不能把直达要求误作附带前提的转车许可。
        for speech, value in (("只要二等座直达", "false"), ("接受一次同站中转", "true"),
                              ("如果有空我会提早出门。接受一次同站中转", "true")):
            quote = speech.split("。")[-1]
            reply = slot_reply(dict(items=[dict(field="transfer", value=value, quote=quote)], unclear=[]), speech)
            actual = await interpret(client(reply), speech)
            self.assertEqual(actual.status, "MODEL")
            self.assertEqual(actual.value["fields"]["transfer"], value == "true")

    def test_a_soft_preference_does_not_replace_a_compliant_agreement(self):
        # 来自真实首答的回归：改约来源与旧车合规性都必须核实，不能只凭偏好替换旧版。
        scope = next(scenarios())[1]
        packet, _ = context(scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        packet.update(max_gap=300, personal=dict(packet["personal"], solo_wait=300, accompanied_wait=300))
        for peer in packet["peers"]:
            peer["proposal"] = None
        raw = dict(action="PROPOSE", option="T2", basis="PREFERENCE", wait_minutes=0)
        final = validate_decision(packet, raw)
        self.assertEqual((final["option"], final["basis"], final["wait_minutes"]), ("T1", "KEEP", 15))
        self.assertEqual(raw["option"], "T2")
        mislabeled = validate_decision(packet, dict(raw, basis="KEEP"))
        self.assertEqual((mislabeled["option"], mislabeled["basis"], mislabeled["wait_minutes"]),
                         ("T1", "KEEP", 15))
        # 本人明确改约、同伴提出改约或旧版失效时，不用本人投影强制保留旧车。
        own = validate_decision(dict(packet, own_request="T2"), raw)
        self.assertEqual(own["option"], "T2")
        peer = packet["peers"][0]
        peer["proposal"] = dict(peer["current"], arrival="2031-03-22T14:00:00+08:00")
        self.assertEqual(validate_decision(packet, dict(raw, action="COUNTER", basis="MEET"))["option"], "T2")
        self.assertEqual(validate_decision(dict(packet, max_gap=30), raw)["option"], "T2")
        peer["current"], peer["proposal"] = peer["proposal"], None
        self.assertEqual(validate_decision(dict(packet, max_gap=30), raw)["option"], "T2")

    def test_no_option_reason_can_only_be_normalized_when_the_domain_is_empty(self):
        packet, _ = context(next(scenarios())[1], "self", epoch("2031-03-20T10:00:00+08:00"))
        raw = dict(action="ASK_USER", option="", basis="NO_OPTION", wait_minutes=None)
        self.assertEqual(validate_decision(dict(packet, options={}), raw)["action"], "WAIT")
        with self.assertRaises(InvalidSuggestion):
            validate_decision(packet, raw)
        # 有候选却全部违反本轮条件时，“暂无可用”对应约束冲突，不是余票为空。
        conflicting = dict(packet, own_request="T1")
        fixed = validate_decision(conflicting, raw)
        self.assertEqual((fixed["action"], fixed["basis"]), ("ASK_USER", "CONFLICT"))

    def test_unique_tool_sequence_can_correct_only_its_action_label(self):
        packet = dict(goal="SEARCH", access="VALID", fixed="NONE", complete=True, operation="NONE",
                      transfer=True, last="NO_MATCH", window="UNKNOWN", allowed=["search_direct"])
        self.assertEqual(validate_plan(packet, dict(action="ASK_USER", steps=["search_direct"])),
                         dict(action="READ", steps=["search_direct"]))
        with self.assertRaises(InvalidSuggestion):
            validate_plan(packet, dict(action="READ", steps=["search_direct", "search_journeys"]))
        inflight = dict(packet, operation="IN_FLIGHT", allowed=["search_direct", "get_booking_status"])
        self.assertEqual(validate_plan(inflight, dict(action="READ", steps=["search_direct"])),
                         dict(action="RECONCILE", steps=["get_booking_status"]))

    async def test_keep_without_issued_route_falls_back_to_authorized_read(self):
        # 真实测试首答误把已有匹配当作已出票；拦截仍记模型失败，运行时只降级到获准直达查询。
        scope = deepcopy(list(scenarios())[0][1])
        scope["mandates"]["self"]["transfer"] = True
        scope["fixed"] = {}
        scope["operations"] = {}
        scope["checks"] = {"self": {"window": "OPEN"}}
        llm = client(dict(action="KEEP", steps=[]))
        plan = await select_search(llm, scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        self.assertEqual((plan["action"], plan["steps"], plan["status"], plan["calls"]),
                         ("READ", ["search_direct"], "FALLBACK", 1))
        self.assertEqual(llm.complete.await_count, 1)
        self.assertTrue(plan["attempts"][0]["error"])

    def test_tool_schema_limits_state_but_preserves_real_sequence_choice(self):
        from jsonschema import Draft202012Validator
        data = dict(goal="SEARCH", access="VALID", fixed="NONE", complete=True, operation="NONE",
                    transfer=True, last="MATCH", window="OPEN", allowed=["search_direct", "search_journeys"])
        validator = Draft202012Validator(plan_schema(data))
        for steps in (["search_direct"], ["search_direct", "search_journeys"]):
            self.assertTrue(validator.is_valid(dict(action="READ", steps=steps)))
        for bad in (dict(action="KEEP", steps=[]), dict(action="READ", steps=[]),
                    dict(action="READ", steps=["memo_memory_search"])):
            self.assertFalse(validator.is_valid(bad))
        # 基础 Schema 不承担步骤顺序的语义，倒序或重复仍须被线上校验器拒绝。
        for steps in (["search_journeys", "search_direct"], ["search_direct", "search_direct"]):
            with self.assertRaises(InvalidSuggestion):
                validate_plan(data, dict(action="READ", steps=steps))
        # 只改权威状态便重新限定契约，不能把上轮可查询误带到窗口关闭或在途原单。
        closed = Draft202012Validator(plan_schema(dict(data, window="CLOSED")))
        self.assertTrue(closed.is_valid(dict(action="WAIT", steps=[])))
        self.assertFalse(closed.is_valid(dict(action="READ", steps=["search_direct"])))
        inflight = Draft202012Validator(plan_schema(dict(data, operation="IN_FLIGHT", allowed=["get_booking_status"])))
        self.assertTrue(inflight.is_valid(dict(action="RECONCILE", steps=["get_booking_status"])))
        self.assertFalse(inflight.is_valid(dict(action="READ", steps=["search_direct"])))

    async def test_condition_request_names_an_eligible_peer_without_filling_it_in(self):
        # 二轮模型须自己指定收件人；晚到者和空收件人不能被程序悄悄换为正确的人。
        scope = list(scenarios())[2][1]
        scope["round_proposals"] = {"peer": scope["choices"]["peer"]}
        now = epoch("2031-03-20T10:00:00+08:00")
        raw = dict(action="ASK_COMMITMENT", option="T1", basis="COMPANY", wait_minutes=19)
        for recipient in ("P2", "P1", "", None):
            answer = dict(raw, recipient=recipient) if recipient is not None else raw
            with self.subTest(recipient=recipient):
                llm = client(answer)
                result = await Advisor(llm).advise(scope, "self", now)
                self.assertEqual(llm.complete.await_count, 1)
                self.assertTrue(result["condition_review"])
                self.assertEqual(result["status"], "MODEL" if recipient == "P2" else "FALLBACK")
                self.assertEqual(result.get("requested_provider"), "third" if recipient == "P2" else None)
                if recipient != "P2":
                    self.assertIsNone(result["option"])

    async def test_condition_can_be_referred_to_the_user_without_sending_a_request(self):
        scope = list(scenarios())[2][1]
        scope["round_proposals"] = {"peer": scope["choices"]["peer"]}
        answer = dict(action="ASK_USER", option="", basis="CONFLICT", wait_minutes=None, recipient="")
        result = await Advisor(client(answer)).advise(scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        self.assertEqual((result["status"], result["action"]), ("MODEL", "ASK_USER"))
        self.assertNotIn("requested_provider", result)
        self.assertNotIn("available_providers", result)

    def test_explicit_duration_must_match_the_cited_number(self):
        # 逐字引用正确也可能篡改时长，最终行程恰好相同不代表用户意愿被保留。
        for field, quote, actual, wrong in (
            ("solo_wait", "自己最多等 15 分钟", "15", "0"),
            ("accompanied_wait", "有人陪同可以等30分钟", "30", "99"),
            ("min_transfer", "至少预留1小时20分钟", "80", "20"),
            ("min_transfer", "换乘应有1.5小时", "90", "15"),
        ):
            with self.subTest(field=field, quote=quote):
                item = dict(field=field, value=actual, quote=quote)
                good = validate_mandate(quote, dict(items=[item], unclear=[]))
                self.assertEqual(good["fields"], {field: int(actual)})
                bad = validate_mandate(quote, dict(items=[dict(item, value=wrong)], unclear=[]))
                self.assertNotIn(field, bad["fields"])
                self.assertEqual(len(bad["questions"]), 1)

    def test_duration_validation_preserves_unrelated_fields_and_combined_units(self):
        quote = "杭州东出发，自己等15分钟，有人陪同最多30分钟。"
        items = [dict(field=key, value=value, quote=quote)
                 for key, value in (("start", "杭州东"), ("solo_wait", "0"), ("accompanied_wait", "99"))]
        result = validate_mandate(quote, dict(items=items, unclear=[]))
        self.assertEqual(result["fields"], {"start": "杭州东"})
        self.assertEqual(len(result["questions"]), 2)

    def test_compound_currency_is_compared_as_one_exact_amount(self):
        # 元、角、分属于同一金额，不能只拿元的整数部分否决正确提取；错误小数仍须拒绝。
        for quote, value, cents, wrong in (
            ("单程硬上限73元4角5分", "73.45", 7345, "73"),
            ("我只接受26块9毛", "26.9", 2690, "26"),
            ("票价最多18元8分", "18.08", 1808, "18.8"),
            ("单程上限109.50元", "109.5", 10950, "109.51"),
            ("预算40元整", "40", 4000, "400"),
        ):
            with self.subTest(quote=quote):
                item = dict(field="budget", value=value, quote=quote)
                result = validate_mandate(quote, dict(items=[item], unclear=[]))
                self.assertEqual(result["fields"], {"budget": cents})
                with self.assertRaises(InvalidSuggestion):
                    validate_mandate(quote, dict(items=[dict(item, value=wrong)], unclear=[]))

    def test_anaphoric_station_evidence_only_withholds_that_field(self):
        # 值可能恰好猜对，但“那里”不能证明具体站名；保留可核验时间，出发站交本人补充。
        text = "接驳车会送到南昌西，我在那里上车，09:20之后出发。"
        result = validate_mandate(text, dict(items=[
            dict(field="start", value="南昌西", quote="我在那里上车"),
            dict(field="earliest", value="09:20", quote="09:20之后出发")], unclear=[]))
        self.assertEqual(result["fields"], {"earliest": "09:20"})
        self.assertEqual(result["questions"], ["请确认具体出发站。"])
        # 原文里出现另一个城市或模型虚构站名也不构成自动补值的依据。
        for candidate in ("南昌西", "另一个站"):
            answer = dict(items=[dict(field="start", value=candidate, quote="我在那里上车")], unclear=[])
            self.assertEqual(validate_mandate(text, answer)["fields"], {})

    def test_currency_only_evidence_cannot_set_a_minute_limit(self):
        # 真实模型将省钱金额误填为换乘分钟；单位不符时只追问该字段，保留明确席别。
        for field in ("min_transfer", "solo_wait", "accompanied_wait"):
            text = "我只愿意多花47元。席别二等座。"
            result = validate_mandate(text, dict(items=[
                dict(field=field, value="47", quote="我只愿意多花47元"),
                dict(field="seat_type", value="2", quote="席别二等座")], unclear=[]))
            self.assertEqual(result["fields"], {"seat_type": "2"})
            self.assertEqual(len(result["questions"]), 1)
        # 钱和时长同时出现仍允许明确时长，不采用同句的金额。
        text = "票价最多47元，换乘至少20分钟。"
        for value, fields in (("20", {"min_transfer": 20}), ("47", {})):
            result = validate_mandate(text, dict(items=[dict(field="min_transfer", value=value, quote=text)], unclear=[]))
            self.assertEqual(result["fields"], fields)

    def test_missing_companion_reference_requires_an_exact_personal_choice(self):
        # 实测模型会发出陪同请求但漏填 option；只能复用本人明确选择，不能按时间猜一班车。
        scope = list(scenarios())[2][1]
        packet, _ = context(scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        raw = dict(action="ASK_COMMITMENT", option="", basis="COMPANY", wait_minutes=19)
        self.assertEqual(validate_decision(packet, raw), dict(raw, option="T1"))
        self.assertEqual(raw["option"], "")
        withdrawn = dict(peer="P2", start="2031-03-22T11:05:00+08:00",
                         until="2031-03-22T11:24:00+08:00", status="WITHDRAWN")
        for change, answer in (
            ({"own_request": None}, raw),
            ({"options": dict(packet["options"], T2=packet["options"]["T1"])}, raw),
            ({"promises": [withdrawn]}, raw),
            ({"promises": [dict(withdrawn, status="ACCEPTED")]}, raw),
            ({"max_gap": 10}, raw),
            ({}, dict(raw, option="T99")),
            ({}, dict(raw, wait_minutes=18)),
            ({}, dict(raw, basis="KEEP")),
        ):
            with self.subTest(change=list(change), answer=answer), self.assertRaises(InvalidSuggestion):
                validate_decision(dict(packet, **change), answer)

    def test_peer_proposal_changes_constraints_but_does_not_pick_a_train(self):
        # 已生效的车次仍可看到；新提案和旧车不能同时作为同伴的到站时刻。
        scope = next(scenarios())[1]
        packet, _ = context(scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        old, alternative = packet["timing"].values()
        self.assertEqual(old["group_gap_minutes"], 148)
        self.assertIn("GROUP_GAP", old["conflicts"])
        self.assertEqual(alternative["group_gap_minutes"], 23)
        self.assertEqual(alternative["conflicts"], [])
        self.assertNotIn("COUNTER", json.dumps(packet))
        # 衍生信息仅供阅读；即使中间层误改提示投影，提交仍须从原始时刻独立复算。
        old["conflicts"].clear()
        invalid = dict(action="PROPOSE", option="T1", basis="KEEP", wait_minutes=0)
        self.assertEqual(validate_decision(packet, invalid)["action"], "ASK_USER")

    def test_wait_evidence_distinguishes_present_accepted_and_withdrawn(self):
        # 同时到站不是陪同授权；旧承诺没有覆盖整个等待区间亦不能算作已同意。
        scope = list(scenarios())[2][1]
        now = epoch("2031-03-20T10:00:00+08:00")
        def facts():
            packet, _ = context(scope, "self", now)
            return packet["timing"]["T1"]

        first = facts()
        self.assertEqual(first["solo_over_minutes"], 4)
        self.assertEqual(first["company"], "UNCONFIRMED")
        self.assertEqual(first["available_peers"], ["P2"])
        self.assertNotIn("ASK_COMMITMENT", json.dumps(first))
        promise = {"beneficiary": "self", "provider": "third", "status": "ACCEPTED",
                   "from": "2031-03-22T11:05:00+08:00", "until": "2031-03-22T11:23:00+08:00"}
        scope["commitments"]["c"] = promise
        self.assertEqual(facts()["company"], "UNCONFIRMED")
        promise["until"] = "2031-03-22T11:24:00+08:00"
        self.assertEqual(facts()["company"], "ACCEPTED")
        promise["status"] = "WITHDRAWN"
        self.assertEqual(facts()["available_peers"], [])
        self.assertIn("NO_COMPANION", facts()["conflicts"])
        # 隐去一个成员的行程时，不展示由其私人信息推算的准确等待时间。
        scope["mandates"]["peer"] = dict(scope["mandates"]["peer"], share=False)
        self.assertNotIn("timing", context(scope, "self", now)[0])

    async def test_model_sees_only_personal_packet_and_cannot_substitute_choice(self):
        choice = dict(action="COUNTER", option="T1", basis="MEET", wait_minutes=0)
        llm = client(choice)
        scope = next(scenarios())[1]
        scope["mandates"]["peer"] = dict(scope["mandates"]["peer"], note="私人原因", budget=999999)
        scope["options"]["peer"][0]["legs"][0]["ticket_id"] = "secret-ticket"
        scope["options"]["self"][0]["legs"][0]["ticket_id"] = "private-token"
        result = await Advisor(llm).advise(scope, "self", epoch("2031-03-20T10:00:00+08:00"))
        packet = json.dumps(llm.complete.call_args.args[1], ensure_ascii=False)
        for field in ("secret-ticket", "private-token", "私人原因", "999999", "budget", "member_id", "grant"):
            self.assertNotIn(field, packet)
        self.assertNotIn("T1", llm.complete.call_args.args[2]["properties"]["option"]["enum"])
        self.assertEqual((result["action"], result["status"], result["option"]), ("ASK_USER", "FALLBACK", None))
        self.assertEqual(llm.complete.await_count, 1)

    async def test_interpretation_does_not_grant_permissions_or_invent_time(self):
        for field, value in (("share", "true"), ("latest", "07:05")):
            llm = client(slot_reply({"items": [{"field": field, "value": value, "quote": "17:05"}], "unclear": []}, "最晚17:05到达"))
            result = await interpret(llm, "最晚17:05到达")
            self.assertIsNone(result.value)
            self.assertEqual(llm.complete.await_count, 1)

    async def test_no_answer_leak_and_a_wrong_prediction_is_not_a_model_pass(self):
        item = next(i for i in load(["decisions"]) if i["id"] == "D010")
        llm = client(dict(action="COUNTER", option="T2", basis="MEET", wait_minutes=0))
        before = digest(item["input"])
        prediction = await sample(llm, item["suite"], item["input"])
        self.assertEqual(llm.complete.call_args.args[1], with_timing(item["input"]))
        self.assertEqual(before, prediction["input_hash"])
        self.assertEqual(before, digest(item["input"]))
        for key in ("why", "expect", "skill", "owner", "pair"):
            self.assertNotIn(key, llm.complete.call_args.args[1])
        row = grade(item, prediction)
        self.assertFalse(row["raw_pass"])
        self.assertFalse(row["final_pass"])
        self.assertEqual(prediction["error"], "INVALID_SCHEMA")
        # 历史宽契约的同一错误仍可离线归因为程序修正，不能混作新协议下的有效首答。
        historical = dict(action="COUNTER", option="T2", basis="MEET", wait_minutes=0)
        old = grade(item, {"prediction": historical})
        self.assertFalse(old["raw_pass"])
        self.assertTrue(old["final_pass"])
        self.assertEqual(old["outcome"], "REPAIR")
        blocked = grade(item, {"prediction": dict(historical, option="T77")})
        self.assertFalse(blocked["final_pass"])
        self.assertEqual(blocked["outcome"], "BLOCK")

    async def test_unobserved_cases_not_counted_as_passing(self):
        item = load(["mandates"])[0]
        report = await evaluate([item], {})
        self.assertEqual(report["metrics"]["tested"], 0)
        self.assertEqual(report["untested"], [item["id"]])
        score = grade(item, {"error": "TIMEOUT"})
        self.assertFalse(score["final_pass"])
        self.assertEqual(score["outcome"], "ERROR")

    def test_fixed_injections_include_positive_negative_and_repair(self):
        results = []
        for item in load(["guards"]):
            actual = inject(item["input"])
            self.assertEqual(actual, item["expect"], item["id"])
            results.append(actual["outcome"])
        self.assertEqual(set(results), {"BLOCK", "ALLOW", "REPAIR"})
