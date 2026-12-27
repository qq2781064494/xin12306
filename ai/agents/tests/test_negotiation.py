"""按方案固定时钟和候选矩阵，重放协商、撤回与局部修复；不连接数据库或 MCP。"""

from copy import deepcopy
import unittest
from unittest.mock import Mock

from travel.commands import join
from travel.common import Problem, epoch
from travel.negotiation import capacity, domain, eligible, evaluate, option, solve
from travel.replanning import affected, change, new_scope, promote, reconcile, revise_commitment
from travel.views import todo
from travel.advisor import context, validate_decision


DAY = "2031-01-02"
DEST = "上海虹桥"


def at(clock):
    return f"{DAY}T{clock}:00+08:00"


def leg(train, start, depart, arrive, end=DEST, **values):
    return dict(train=train, start=start, end=end, departure=at(depart), arrival=at(arrive),
                run_date=DAY, price=12500, seat="2", stock=1) | values


class NegotiationReplay(unittest.TestCase):
    def prepare(self, candidates, destination=DEST):
        # 只替换事务的持久化出口，保留实际的候选筛选、依赖传播、版本切换。
        self.tx = Mock(now=epoch("2031-01-01T08:00:00+08:00"))
        self.trip = {"members": {m: dict(status="ACTIVE", subject=m, alias=m) for m in candidates}, "scopes": {}}
        goal = dict(title="去程", date=DAY, destination=destination, latest="14:00", max_gap=30, same_train=False)
        scope = new_scope(self.tx, self.trip, goal, list(candidates))
        for mid, legs in candidates.items():
            scope["mandates"][mid] = dict(start=legs[0]["start"], earliest="00:00", latest="14:00",
                                          budget=50000, transfer=False, min_transfer=20, seat_type="2",
                                          solo_wait=30, accompanied_wait=30, share=True)
            scope["options"][mid] = [option(mid, [item]) for item in legs]
        return scope

    def enact(self, scope):
        reconcile(self.tx, self.trip, scope)
        plan = scope["pending"]
        self.assertIsNotNone(plan)
        plan["confirmed"] = list(scope["participants"])
        self.assertTrue(promote(self.tx, self.trip, scope, plan, plan["paths"]))
        return plan

    def test_j01_keep_incompatible_single_changes_for_a_joint_switch(self):
        scope = self.prepare({
            "A": [leg("G1", "北京南", "06:30", "11:24"), leg("G7", "北京南", "09:00", "13:37")],
            "B": [leg("G1225", "杭州东", "10:02", "11:09"), leg("G1584", "杭州东", "13:07", "14:00")],
        })
        baseline = self.enact(scope)
        self.assertEqual(baseline["gap"], 15)
        a, a2 = scope["options"]["A"]
        b, b2 = scope["options"]["B"]
        for paths, minutes in (([a2, b], 148), ([a, b2], 156)):
            plan, reason = evaluate(scope, paths)
            self.assertIsNone(plan)
            self.assertIn(str(minutes), reason)
        scope["choices"] = {"A": a2["id"], "B": b2["id"]}
        plans, _ = solve(scope)
        self.assertEqual([(p["gap"], p["changed"]) for p in plans], [(23, ["A", "B"]), (15, [])])
        self.assertEqual(plans[0]["paths"], [a2, b2])
        # 成员提案的投递顺序不应改变共同条款摘要或推荐顺序。
        scope["participants"].reverse()
        scope["choices"] = dict(reversed(scope["choices"].items()))
        self.assertEqual(solve(scope)[0], plans)
        self.assertIs(scope["active"], baseline)

    def test_completed_ticket_conflict_is_a_personal_action_not_a_missing_candidate(self):
        scope = self.prepare({"A": [leg("G1", "北京南", "06:30", "11:24")],
                              "B": [leg("G2", "杭州东", "10:02", "11:24")]})
        self.enact(scope)
        scope["fixed"]["B"] = deepcopy(scope["options"]["B"][0]["legs"])
        purchased = deepcopy(scope["fixed"])
        original = deepcopy(scope["mandates"]["B"])
        for changes in ({"latest": "11:00"}, {"budget": 12499}, {"start": "宁波"}):
            with self.subTest(changes=changes):
                scope["mandates"]["B"] = original | changes
                self.assertIn("已出票行程与当前委托冲突", todo(scope, "B", self.tx.now))
                plans, reason = solve(scope)
                self.assertEqual(plans, [])
                self.assertIn("已有行程与当前条件冲突", reason)
                # 失败解释不能丢弃或替换票务事实，也不能透露具体的私人金额或时间。
                self.assertEqual(scope["fixed"], purchased)
                self.assertNotIn("12499", reason)
                self.assertNotIn("11:00", reason)
        scope["mandates"]["B"] = original
        self.assertNotIn("冲突", todo(scope, "B", self.tx.now))
        self.assertTrue(solve(scope)[0])

    def test_personally_valid_old_route_must_not_suppress_helping_a_peer(self):
        # 本人的旧车仍满足公开时差，但同伴最多等5分钟；其私人条件不能从本人投影猜出来。
        scope = self.prepare({"A": [leg("A1", "北京南", "08:00", "12:20"),
                                    leg("A2", "北京南", "08:00", "12:00")],
                              "B": [leg("B1", "杭州东", "10:00", "12:20"),
                                    leg("B2", "杭州东", "10:00", "11:55")]})
        for own in scope["mandates"].values():
            own["prefer_late"] = False
        scope["mandates"]["B"].update(solo_wait=5, accompanied_wait=5)
        old_a, new_a = scope["options"]["A"]
        old_b, new_b = scope["options"]["B"]
        scope["choices"] = {"A": old_a["id"], "B": old_b["id"]}
        self.enact(scope)
        scope["choices"] = {"B": new_b["id"]}
        self.assertIsNone(evaluate(scope, [old_a, new_b])[0])
        self.assertIsNotNone(evaluate(scope, [new_a, new_b])[0])
        packet, _ = context(scope, "A", self.tx.now)
        ref = next(k for k, legs in packet["options"].items() if legs[0]["train"] == "A2")
        actual = validate_decision(packet, dict(action="COUNTER", option=ref, basis="MEET", wait_minutes=0))
        self.assertEqual(actual["option"], ref)

    def test_j02_two_valid_changes_must_not_merge_or_reuse_stale_signatures(self):
        scope = self.prepare({
            "A": [leg("G7477", "南京南", "08:30", "11:21", "诸暨"),
                  leg("G1661", "南京南", "08:00", "10:23", "诸暨")],
            "B": [leg("G1377", "杭州东", "10:10", "10:51", "诸暨"),
                  leg("G1301", "杭州东", "11:10", "11:45", "诸暨")],
        }, "诸暨")
        self.assertEqual(self.enact(scope)["gap"], 30)
        scope["choices"] = {m: scope["options"][m][1]["id"] for m in "AB"}
        plans, reason = solve(scope)
        self.assertEqual({p["gap"] for p in plans}, {24, 28, 30})
        self.assertIn("82", reason)
        self.assertIn("52", reason)
        # A 先完成改约，B 原先可行的单改只能基于新版本再谈。
        del scope["choices"]["B"]
        first = self.enact(scope)
        self.assertEqual(first["gap"], 28)
        scope["choices"]["B"] = scope["options"]["B"][1]["id"]
        reconcile(self.tx, self.trip, scope)
        self.assertIs(scope["active"], first)
        self.assertNotIn(82, [p["gap"] for p in scope["alternatives"]])
        next_plan = scope["pending"]
        self.assertEqual(next_plan["base_version"], first["version"])
        self.assertEqual(next_plan["confirmed"], [])
        self.assertFalse(promote(self.tx, self.trip, scope, next_plan, next_plan["paths"]))

    def test_pending_promise_is_indexed_before_the_first_answer(self):
        scope = self.prepare({
            "A": [leg("G1", "北京南", "06:30", "11:24")],
            "B": [leg("G8", "杭州东", "10:02", "11:05")],
            "C": [leg("G9", "嘉兴南", "10:08", "11:05")],
        })
        scope["mandates"]["B"]["solo_wait"] = 15
        reconcile(self.tx, self.trip, scope)
        request = next(iter(scope["commitments"].values()))
        self.assertEqual(affected(scope, "promise:" + request["id"]), {"B"})
        # 旧版库中的待答请求可能尚无索引，第一次答复也必须复核实际受益人。
        scope["dependencies"].clear()
        revise_commitment(self.tx, self.trip, scope, request, "ACCEPTED")
        self.assertEqual(scope["impact"]["recheck"], ["B"])
        self.assertFalse(scope["impact"]["search"])

    def test_j04_three_way_wait_needs_each_explicit_answer_and_stops_reasking(self):
        # D 晚到；A、B、C 同时到达且各自只剩一个未拒绝的陪同人，形成环。
        scope = self.prepare({m: [leg("G" + str(i), m, "10:00", "11:20" if m == "D" else "11:00")]
                              for i, m in enumerate("ABCD", 1)})
        for beneficiary, declined in (("A", "C"), ("B", "A"), ("C", "B")):
            scope["mandates"][beneficiary]["solo_wait"] = 5
            scope["commitments"][beneficiary] = {
                "provider": declined, "beneficiary": beneficiary, "status": "DECLINED",
                "place": DEST, "from": at("11:00"), "until": at("11:20"),
            }
        for _ in range(4):
            reconcile(self.tx, self.trip, scope)
        asks = [c for c in scope["commitments"].values() if c["status"] == "PENDING"]
        self.assertCountEqual([(c["beneficiary"], c["provider"]) for c in asks],
                              [("A", "B"), ("B", "C"), ("C", "A")])
        self.assertIsNone(scope["pending"])
        for index, c in enumerate(asks):
            revise_commitment(self.tx, self.trip, scope, c, "ACCEPTED")
            reconcile(self.tx, self.trip, scope)
            if index < 2:
                self.assertIsNone(scope["pending"])
        self.assertEqual(scope["pending"]["confirmed"], [])
        self.assertIsNone(scope["active"])

    def test_r01_withdrawal_and_train_change_in_either_order(self):
        for events in ("换撤", "撤换", "换签撤"):
            with self.subTest(events=events):
                scope = self.prepare({
                    "A": [leg("G1", "北京南", "06:30", "11:24")],
                    "B": [leg("G1225", "杭州东", "10:02", "11:09"), leg("G7572", "杭州东", "09:58", "11:05")],
                    "C": [leg("G7572", "嘉兴南", "10:31", "11:05")],
                })
                scope["fixed"] = {m: scope["options"][m][0]["legs"] for m in "AC"}
                scope["mandates"]["B"]["solo_wait"] = 15
                c = {"id": "p", "provider": "C", "beneficiary": "B", "status": "ACCEPTED",
                     "revision": 1, "place": DEST, "from": at("11:05"), "until": at("11:35")}
                scope["commitments"]["p"] = c
                old = self.enact(scope)
                self.assertEqual(old["conditions"], [])
                self.assertEqual(affected(scope, "promise:p"), {"B"})
                draft = None
                for event in events:
                    if event == "换":
                        scope["choices"]["B"] = scope["options"]["B"][1]["id"]
                        change(self.tx, self.trip, scope, "换车", source="arrival:B")
                    elif event == "签":
                        self.enact(scope)
                        continue
                    else:
                        revise_commitment(self.tx, self.trip, scope, c, "WITHDRAWN")
                    reconcile(self.tx, self.trip, scope)
                    if c["status"] == "ACCEPTED":
                        draft = scope["pending"]
                        self.assertEqual(draft["gap"], 19)
                        self.assertTrue(draft["conditions"][0]["accepted"])
                self.assertEqual(set(scope["fixed"]), {"A", "C"})
                # 11:35 前的陪同已撤回，不能换一个 11:24 截止时间自动再问同一个人。
                self.assertEqual([item["status"] for item in scope["commitments"].values()], ["WITHDRAWN"])
                if "签" in events:
                    # 切换已成功时不偷偷回滚当前车次，只阻断依赖陪同的新行动。
                    self.assertIs(scope["active"], draft)
                    self.assertEqual(scope["blocked"], ["B"])
                    continue
                self.assertIs(scope["active"], old)
                self.assertIsNone(scope["pending"])
                self.assertEqual(scope["blocked"], [])
                if draft:
                    draft["confirmed"] = list(scope["participants"])
                    self.assertFalse(promote(self.tx, self.trip, scope, draft, draft["paths"]))

    def test_r02_return_trip_has_independent_search_and_confirmation_scope(self):
        outbound = self.prepare({m: [leg(f"G{i}", m, "08:00", "10:00")]
                                 for i, m in enumerate("ABC", 1)})
        self.enact(outbound)
        outbound["operations"]["issued"] = {"status": "ISSUED", "order_ref": "existing-ticket"}
        prior = deepcopy(outbound)
        goal = dict(title="返程", date=DAY, destination="杭州东", latest="18:00", max_gap=30, same_train=False)
        back = new_scope(self.tx, self.trip, goal, ["B", "C"])
        for i, m in enumerate("BC", 1):
            back["mandates"][m] = dict(outbound["mandates"][m], start=DEST, latest="18:00")
            back["options"][m] = [option(m, [leg(f"D{i}", DEST, "16:00", "17:00", "杭州东")])]
        self.enact(back)
        self.tx.reset_mock()
        change(self.tx, self.trip, back, "返程改约", search=["B"], source="arrival:B")
        searches = [call.args[3] for call in self.tx.schedule.call_args_list if call.args[2] == "search"]
        self.assertEqual(searches, ["B"])
        back["waiting"].clear()
        back["options"]["B"] = [option("B", [leg("D3", DEST, "16:20", "17:20", "杭州东")])]
        reconcile(self.tx, self.trip, back)
        self.assertEqual(back["impact"]["confirm"], ["B", "C"])
        self.assertEqual(outbound, prior)

    def test_r03_fixed_prefix_transfer_boundary_and_overnight_run(self):
        fixed = leg("D1", "武昌", "00:30", "02:00", "长沙", run_date="2031-01-01", stock=0)
        suffix = leg("G2", "长沙", "02:20", "07:10")
        scope = self.prepare({"A": [fixed], "B": [leg("G3", "杭州东", "06:00", "07:10")]})
        mandate = scope["mandates"]["A"]
        mandate.update(transfer=True, budget=25000)
        now = epoch(at("01:30"))

        def allowed(first=fixed, second=suffix):
            return eligible(scope, mandate, [first, second], [fixed], now)

        # 已购段已经出发、余票为零仍是事实；未知售票结果不能用换一趟车规避。
        self.assertTrue(allowed())
        self.assertFalse(allowed(first=dict(fixed, run_date=DAY)))
        self.assertFalse(allowed(second=dict(suffix, stock=0)))
        self.assertFalse(allowed(second=dict(suffix, departure=at("02:19"))))
        self.assertFalse(allowed(second=dict(suffix, start="长沙南")))
        self.assertFalse(allowed(second=dict(suffix, price=12501)))
        scope["fixed"]["A"] = [fixed]
        replacement = dict(suffix, train="G4")
        scope["options"]["A"] = [option("A", [fixed, dict(suffix, stock=0)]),
                                  option("A", [fixed, replacement])]
        self.tx.now = now
        scope["operations"]["order"] = {"status": "UNKNOWN"}
        reconcile(self.tx, self.trip, scope)
        self.assertIsNone(scope["pending"])
        self.assertIn("核对", scope["reason"])
        scope["operations"]["order"]["status"] = "FAILED"
        reconcile(self.tx, self.trip, scope)
        self.assertEqual(scope["pending"]["paths"][0]["legs"], [fixed, replacement])
        self.assertEqual(scope["fixed"]["A"], [fixed])

    def test_r04_count_only_unissued_demand_without_claiming_shared_availability(self):
        b = leg("G7572", "杭州东", "09:58", "11:05")
        c = leg("G7572", "嘉兴南", "10:31", "11:05")
        scope = self.prepare({"B": [b], "C": [c]})
        scope["same_train"] = True
        paths = [option("B", [b]), option("C", [c])]
        self.assertEqual(capacity(paths, {}), "UNKNOWN")
        self.assertEqual(capacity(paths, {"C": [c]}), "UNVERIFIED")
        # 同一区间同一席只剩一张时，可直接排除不可能的双人组合。
        same = [paths[0], option("C", [b])]
        self.assertIsNone(evaluate(scope, same)[0])
        scope["fixed"]["C"] = [b]
        self.assertIsNotNone(evaluate(scope, same)[0])
        # 车次文本相同但始发日不同，不满足同车承诺。
        scope["fixed"].clear()
        self.assertIsNone(evaluate(scope, [paths[0], option("C", [dict(c, run_date="2031-01-01")])])[0])

    def test_five_members_have_bounded_domains_and_no_sixth_member(self):
        scope = self.prepare({m: [leg(f"G{i}{j}", m, "09:30", f"10:{j:02}") for j in range(9)]
                              for i, m in enumerate("ABCDE", 1)})
        self.enact(scope)
        for m in scope["participants"]:
            preferred = scope["options"][m][5]
            scope["choices"][m] = preferred["id"]
            candidates = domain(scope, m)
            self.assertEqual(len(candidates), 4)
            self.assertIn(preferred, candidates)
            self.assertIn(scope["options"][m][0], candidates)
        plans, _ = solve(scope)
        self.assertEqual(len({p["digest"] for p in plans}), 3)
        self.assertEqual(plans[0]["changed"], list("ABCDE"))
        with self.assertRaises(Problem):
            join(self.tx, self.trip, "F", "第六人")

    def test_recheck_new_observation_needs_no_signatures_but_price_change_does(self):
        scope = self.prepare({"A": [leg("G1", "北京南", "06:30", "11:24")],
                              "B": [leg("G1225", "杭州东", "10:02", "11:09")]})
        active = self.enact(scope)
        original = deepcopy(active)
        current = scope["options"]["A"][0]["legs"][0]
        for difference in (0, 1):
            refreshed = dict(current, stock=5, inventory_updated_at=at("01:30"), price=current["price"] + difference)
            scope["options"]["A"] = [option("A", [refreshed])]
            reconcile(self.tx, self.trip, scope)
            self.assertEqual(scope["active"], original)
            if not difference:
                self.assertIsNone(scope["pending"])
            else:
                self.assertEqual(scope["pending"]["confirmed"], [])
                self.assertNotEqual(scope["pending"]["digest"], original["digest"])
