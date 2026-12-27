"""部分出票后的定向协商轮次；仅固定模型答复，不连接模型、MCP或业务库。"""

from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock

from travel.common import epoch
from travel.evaluation import scenarios
from travel.negotiation import option
from travel.personal import PersonalAgent
from travel.providers import ModelClient, ModelReply


def pending_repair():
    scope = deepcopy(list(scenarios())[2][1])
    scope.update(pending=None, operations={}, waiting={}, blocked=["self"], choices={})
    scope["fixed"] = {m: deepcopy(scope["options"][m][0]["legs"]) for m in ("peer", "third")}
    for m in scope["mandates"]:
        scope["mandates"][m] = deepcopy(scope["mandates"][m])
        if m != "self":
            scope["mandates"][m]["solo_wait"] = 30
    # 生效版仍是11:09的旧车，新候选只剩11:05；固定两人的票不能拿去再次模型选车。
    old = deepcopy(scope["options"]["self"][0]["legs"][0])
    old.update(train="G1225", departure="2031-03-22T10:02:00+08:00", arrival="2031-03-22T11:09:00+08:00")
    scope["active"]["paths"] = [option("self", [old]) if p["member_id"] == "self" else p
                                   for p in scope["active"]["paths"]]
    trip = dict(members={m: dict(status="ACTIVE") for m in scope["participants"]})
    return trip, scope


class PartialConditionRound(unittest.IsolatedAsyncioTestCase):
    def model(self):
        model = ModelClient()
        model.complete = AsyncMock(side_effect=[
            ModelReply(json.dumps(dict(action="PROPOSE", option="T1", basis="PREFERENCE", wait_minutes=19))),
            ModelReply(json.dumps(dict(action="ASK_COMMITMENT", option="T1", basis="COMPANY", wait_minutes=19,
                                       recipient="P2")))])
        return model

    async def test_existing_plan_routes_unconfirmed_obligation_back_to_its_owner(self):
        trip, scope = pending_repair()
        fixed = deepcopy(scope["fixed"])
        model = self.model()
        result = await PersonalAgent(None, model).negotiate(trip, scope, epoch("2031-03-20T10:00:00+08:00"), 3)
        self.assertEqual(model.complete.await_count, 2)
        self.assertEqual(set(result), {"self"})
        own = result["self"]
        self.assertTrue(own["condition_review"])
        self.assertEqual((own["action"], own["requested_provider"], own["status"]),
                         ("ASK_COMMITMENT", "third", "MODEL"))
        self.assertNotIn("recipient", model.complete.await_args_list[0].args[2]["properties"])
        self.assertIn("recipient", model.complete.await_args_list[1].args[2]["properties"])
        self.assertEqual(scope["fixed"], fixed)
        self.assertFalse(scope["commitments"])  # 模型请求还不是对方答应，也不是本次方法直接发出的通知。

    async def test_one_round_cap_never_spends_a_second_model_request(self):
        trip, scope = pending_repair()
        model = self.model()
        result = await PersonalAgent(None, model).negotiate(trip, scope, epoch("2031-03-20T10:00:00+08:00"), 1)
        self.assertEqual(model.complete.await_count, 1)
        self.assertNotIn("requested_provider", result["self"])
        self.assertEqual(result["self"]["status"], "CORRECTED")

    async def test_declined_only_companion_is_not_asked_again(self):
        trip, scope = pending_repair()
        scope["commitments"]["declined"] = dict(provider="third", beneficiary="self", status="DECLINED",
            place=scope["destination"], **{"from": "2031-03-22T11:05:00+08:00", "until": "2031-03-22T11:24:00+08:00"})
        model = self.model()
        model.complete.side_effect = AssertionError("无人可请求时应由状态机转本人，不继续模型轮次")
        result = await PersonalAgent(None, model).negotiate(trip, scope, epoch("2031-03-20T10:00:00+08:00"), 3)
        self.assertEqual((result["self"]["action"], result["self"]["status"]), ("ASK_USER", "RULE"))
        model.complete.assert_not_awaited()
