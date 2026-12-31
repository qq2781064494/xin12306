"""联合求解器离线对照：枚举器不调用生产的 domain、evaluate、capacity 或 solve。"""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta
from itertools import product
from random import Random
import unittest
from unittest.mock import Mock, patch

from travel import negotiation
from travel.common import digest
from travel.negotiation import domain, option, solve
from travel.replanning import reconcile


BASE = datetime.fromisoformat("2031-01-02T10:00:00+08:00")


def at(minutes):
    return (BASE + timedelta(minutes=minutes)).isoformat()


def leg(train, minute, *, origin="南京南", end="上海虹桥", stock=5, start=-60):
    return dict(train=train, start=origin, end=end, run_date="2031-01-02",
                departure=at(start), arrival=at(minute), stock=stock, seat="2", price=10000)


def scope_for(rows, gap=0):
    mandates = {m: dict(start=paths[0]["start"], earliest="00:00", latest="23:59", budget=20000,
                        transfer=False, min_transfer=20, seat_type="2", solo_wait=30,
                        accompanied_wait=60, share=True) for m, paths in rows.items()}
    return dict(participants=list(rows), active=None, choices={}, decisions={}, fixed={}, commitments={},
                mandates=mandates, max_gap=gap, same_train=False, destination="上海虹桥",
                date="2031-01-02", latest="23:59",
                options={m: [option(m, [item]) for item in paths] for m, paths in rows.items()})


def reference(scope, allowed=None):
    """每人已完成私人筛选；此处独立穷举组合、等待、已购占用和排名，允许多个解。"""
    members = sorted(scope["participants"])
    active = {p["member_id"]: p["id"] for p in (scope["active"] or {}).get("paths", [])}
    answers = []
    # 指定旧短名单时仍沿用全量候选中的名次，以便重放修复前的抽样误差。
    ranks = [[i for i, p in enumerate(scope["options"][m]) if allowed is None or p["id"] in allowed[m]]
             for m in members]
    for indices in product(*ranks):
        paths = {m: scope["options"][m][i] for m, i in zip(members, indices)}
        last_legs = [p["legs"][-1] for p in paths.values()]
        times = {m: datetime.fromisoformat(item["arrival"]) for m, item in zip(members, last_legs)}
        latest, first = max(times.values()), min(times.values())
        gap = (int((latest - first).total_seconds()) + 59) // 60
        if gap > scope["max_gap"]:
            continue
        if scope["same_train"]:
            if len({(item["run_date"], item["train"], item["end"]) for item in last_legs}) > 1:
                continue
            if any(datetime.fromisoformat(item["departure"]) >= first for item in last_legs):
                continue
        unpaid = [item for m, p in paths.items() for item in p["legs"][len(scope["fixed"].get(m, [])):]]
        keys = [(item["run_date"], item["train"], item["seat"], item["start"], item["end"]) for item in unpaid]
        demand = Counter(keys)
        if any(demand[key] > item["stock"] for key, item in zip(keys, unpaid)):
            continue
        conditions = []
        for m, t in times.items():
            limits = scope["mandates"][m]
            if latest - t <= timedelta(minutes=limits["solo_wait"]):
                continue
            present = {other for other, when in times.items() if other != m and when <= t}
            covering = [c for c in scope["commitments"].values() if c["beneficiary"] == m
                        and c["place"] == scope["destination"] and datetime.fromisoformat(c["from"]) <= t
                        and datetime.fromisoformat(c["until"]) >= latest]
            accepted = present & {c["provider"] for c in covering if c["status"] == "ACCEPTED"}
            refused = {c["provider"] for c in covering if c["status"] in {"WITHDRAWN", "EXPIRED", "DECLINED"}}
            providers = accepted or present - refused
            if not providers or latest - t > timedelta(minutes=limits["accompanied_wait"]):
                break
            conditions.append({"provider": min(providers), "beneficiary": m, "place": scope["destination"],
                               "from": t.isoformat(), "until": latest.isoformat(), "accepted": bool(accepted)})
        else:
            refs = [[m, p["id"]] for m, p in paths.items()]
            key = digest([refs, conditions])
            if key not in scope.get("unavailable_plans", {}) and key not in scope.get("declined_plans", {}):
                score = (sum(scope["choices"].get(m, ref) != ref for m, ref in refs),
                         any(not c["accepted"] for c in conditions),
                         sum(active.get(m) != ref for m, ref in refs),
                         -sum(scope["decisions"].get(m, {}).get("option") == ref for m, ref in refs),
                         max(indices), gap, key)
                answers.append(score)
    return [score[-1] for score in sorted(answers)[:3]]


def examples(seed=20261226, count=160):
    """固定种子的独立小矩阵。各人候选顺序代表已确定的私人偏好，不重新排序。"""
    rng = Random(seed)
    for case in range(count):
        members = "ABCDE"[:2 + case % 4]
        trains = [leg(f"G{i}", rng.choice([0, 0, 5, 10, 20, 40]), stock=rng.randint(1, 5)) for i in range(8)]
        scope = scope_for({m: rng.sample(trains, rng.randint(2, 5)) for m in members}, rng.choice([0, 10, 20, 45]))
        scope["same_train"] = case % 5 == 0
        if case % 3 == 0:
            scope["active"] = {"paths": [rng.choice(paths) for paths in scope["options"].values()]}
        for m in members:
            paths = scope["options"][m]
            if rng.randrange(8) == 0:
                paths[:] = [paths[0]]
                scope["fixed"][m] = paths[0]["legs"]
            if rng.randrange(3) == 0:
                scope["choices"][m] = rng.choice(paths)["id"]
            if rng.randrange(3) == 0:
                scope["decisions"][m] = {"option": rng.choice(paths)["id"]}
            scope["mandates"][m].update(solo_wait=rng.choice([0, 5, 30]), accompanied_wait=rng.choice([10, 45]))
            if rng.randrange(2) == 0:
                scope["commitments"][m] = {"beneficiary": m, "provider": rng.choice(members.replace(m, "")),
                    "place": scope["destination"], "from": at(0), "until": at(20),
                    "status": rng.choice(["ACCEPTED", "DECLINED", "EXPIRED", "WITHDRAWN"])}
        yield scope


def five_members(*, dense):
    # 每人 50 直达 + 50 中转推荐 + 1 原车精查的数量上界；这里只模拟等量候选。
    rows = {m: [leg(f"G{n}{i:03}", 0 if dense else n + 6*i) for i in range(101)]
            for n, m in enumerate("ABCDE")}
    if not dense:
        for paths in rows.values():
            paths[97] = leg("G99", 359)
    return scope_for(rows)


class JointSearch(unittest.TestCase):
    @staticmethod
    def companion_scope():
        # C、D 均已在场，按成员号默认询问 C。A 本次明确请求 D，B 是最后到达的人。
        scope = scope_for({"A": [leg("G1", 10)], "B": [leg("D1", 20)],
                           "C": [leg("D2", 0)], "D": [leg("D3", 0)]}, gap=20)
        scope["mandates"]["A"]["solo_wait"] = 5
        scope.update(revision=7, decision_revision=7)
        scope["decisions"]["A"] = dict(action="ASK_COMMITMENT", status="MODEL",
            option=scope["options"]["A"][0]["id"], requested_provider="D", wait_from=at(10), wait_until=at(20))
        return scope

    def test_exact_model_request_selects_a_peer_but_cannot_accept_for_them(self):
        scope = self.companion_scope()
        for status in ("MODEL", "CORRECTED"):
            scope["decisions"]["A"]["status"] = status
            plans, _ = solve(scope)
            self.assertEqual(plans[0]["conditions"], [{"beneficiary": "A", "provider": "D",
                "place": scope["destination"], "from": at(10), "until": at(20), "accepted": False}])
            self.assertFalse(scope["commitments"])
        scope["mandates"]["A"]["solo_wait"] = 10
        self.assertEqual(solve(scope)[0][0]["conditions"], [])

    def test_unbound_model_requests_cannot_choose_the_provider(self):
        for difference in ({"action": "COUNTER"}, {"status": "FALLBACK"}, {"requested_provider": "A"},
                           {"requested_provider": "B"}, {"requested_provider": "X"}, {"wait_from": at(9)},
                           {"wait_until": at(21)}, {"option": "other"}):
            with self.subTest(difference=difference):
                scope = self.companion_scope()
                scope["decisions"]["A"].update(difference)
                self.assertEqual(solve(scope)[0][0]["conditions"][0]["provider"], "C")
        for change in ("revision", "missing", "same_time_other_train", "new_last_arrival"):
            with self.subTest(change=change):
                scope = self.companion_scope()
                if change == "revision":
                    scope["revision"] += 1
                elif change == "missing":
                    del scope["revision"], scope["decision_revision"]
                elif change == "same_time_other_train":
                    scope["options"]["A"] = [option("A", [leg("G2", 10)])]
                else:
                    scope["options"]["B"] = [option("B", [leg("D1", 19)])]
                self.assertEqual(solve(scope)[0][0]["conditions"][0]["provider"], "C")

    def test_model_request_never_displaces_consent_or_reopens_a_refusal(self):
        scope = self.companion_scope()
        existing = {"provider": "C", "beneficiary": "A", "place": scope["destination"],
                    "from": at(5), "until": at(30), "status": "ACCEPTED"}
        scope["commitments"] = {"old": existing}
        condition = solve(scope)[0][0]["conditions"][0]
        self.assertEqual((condition["provider"], condition["accepted"]), ("C", True))
        for status in ("WITHDRAWN", "DECLINED", "EXPIRED"):
            scope["commitments"] = {"no": dict(existing, provider="D", status=status)}
            condition = solve(scope)[0][0]["conditions"][0]
            self.assertEqual((condition["provider"], condition["accepted"]), ("C", False))
        scope["commitments"]["other"] = dict(existing, status="WITHDRAWN")
        self.assertEqual(solve(scope)[0], [])

    def test_sample_omits_only_feasible_meeting(self):
        scope = scope_for({"A": [leg(f"G{i}", i) for i in (0, 10, 20, 30)], "B": [leg("D1", 10)]})
        self.assertNotIn(scope["options"]["A"][1], domain(scope, "A"))
        self.assertEqual(len(reference(scope)), 1)
        self.assertEqual([p["digest"] for p in solve(scope)[0]], reference(scope))

    def test_conditional_sample_must_not_hide_a_ready_plan(self):
        scope = scope_for({"A": [leg(f"G{i}", i) for i in (0, 20, 30, 40)],
                           "B": [leg("D1", 20)], "C": [leg("D2", 0)]}, gap=20)
        scope["mandates"]["A"]["solo_wait"] = 0
        plans, _ = solve(scope)
        self.assertEqual([p["digest"] for p in plans], reference(scope))
        self.assertEqual(plans[0]["conditions"], [])
        self.assertFalse(plans[1]["conditions"][0]["accepted"])
        scope["unavailable_plans"] = {plans[0]["digest"]: 1}
        self.assertEqual([p["digest"] for p in solve(scope)[0]], reference(scope))

    def test_declined_and_unavailable_digests_do_not_occupy_top_three(self):
        scope = scope_for({"A": [leg(f"G{i}", 5) for i in range(5)], "B": [leg("D1", 5)]})
        first, second, _ = reference(scope)
        scope["declined_plans"] = {first: True}
        scope["unavailable_plans"] = {second: 1}
        plans, _ = solve(scope)
        self.assertEqual([p["digest"] for p in plans], reference(scope))
        self.assertEqual(len(plans), 3)
        scope["options"]["A"] = scope["options"]["A"][:2]
        self.assertIn("余票", solve(scope)[1])
        scope["options"]["A"] = scope["options"]["A"][:1]
        self.assertEqual(solve(scope), ([], "此版本已被拒绝，等待新的提案"))

    def test_multiple_accepted_promises_are_order_independent(self):
        scope = scope_for({"A": [leg("G1", 10)], "B": [leg("D1", 20)],
                           "C": [leg("D2", 0)], "D": [leg("D3", 0)]}, gap=20)
        scope["mandates"]["A"]["solo_wait"] = 5
        scope["commitments"] = {m: {"provider": m, "beneficiary": "A", "place": scope["destination"],
                                    "from": at(5), "until": at(30), "status": "ACCEPTED"} for m in "DC"}
        plans, reason = solve(scope)
        self.assertEqual([p["digest"] for p in plans], reference(scope))
        scope["commitments"] = dict(reversed(scope["commitments"].items()))
        self.assertEqual((plans, reason), solve(scope))

    def test_overlapping_promises_do_not_combine_or_survive_withdrawal(self):
        # A 需要 10:10–10:20 全程陪同。两段虽有交集，同一人也不能自动续接承诺。
        scope = self.companion_scope()
        consent = {"provider": "C", "beneficiary": "A", "place": scope["destination"], "status": "ACCEPTED"}
        scope["commitments"] = {
            "early": {**consent, "from": at(5), "until": at(15)},
            "late": {**consent, "from": at(12), "until": at(25)},
            "other": {**consent, "place": "上海南", "from": at(5), "until": at(25)},
        }
        for status, expected in (("PENDING", ("D", False)), ("ACCEPTED", ("C", True)), ("WITHDRAWN", ("D", False))):
            scope["commitments"]["exact"] = {**consent, "status": status, "from": at(10), "until": at(20)}
            plans, _ = solve(scope)
            item, = plans[0]["conditions"]
            self.assertEqual((item["provider"], item["accepted"]), expected)

    def test_pending_bound_preserves_visit_order_when_search_is_truncated(self):
        # 首选要陪同、次选不用。限额下仍先核验原有首选，完整搜索才有机会找到次选。
        scope = scope_for({"A": [leg("G1", 0)], "B": [leg("D1", 20), leg("D2", 0)],
                           "C": [leg("D3", 0)]}, gap=20)
        scope["mandates"]["A"]["solo_wait"] = 0
        scope["commitments"]["past"] = {"beneficiary": "A", "provider": "C", "place": scope["destination"],
                                          "status": "EXPIRED", "from": at(0), "until": at(10)}
        with patch.object(negotiation, "MAX_COMBINATIONS", 1):
            plans, reason = solve(scope)
        self.assertIn("上限", reason)
        self.assertEqual([p["gap"] for p in plans], [20])
        self.assertEqual([p["gap"] for p in solve(scope)[0]], [0, 20])

    def test_adjacent_intervals_do_not_share_seat_demand(self):
        # 同一车次可以分段复用座位；提前一分钟上车需要票务复核，不能直接认定余票不足。
        first = leg("G1", 0, end="苏州北", stock=1)
        for start, expected in ((0, "UNVERIFIED"), (-1, "UNKNOWN")):
            second = leg("G1", 20, origin="苏州北", stock=1, start=start)
            paths = [option("B", [second]), option("A", [first])]
            self.assertEqual(negotiation.capacity(paths, {}), expected)

    def test_actual_reconcile_keeps_paid_prefix_and_filters_stale_alternatives(self):
        prefix = leg("D1", -60, origin="合肥南", end="南京南", stock=0, start=-120)
        suffixes = [leg(f"G{i}", i, start=-40, stock=1) for i in (0, 10, 20, 30)]
        scope = scope_for({"A": [prefix], "B": [suffixes[1]]})
        scope["mandates"]["A"]["transfer"] = True
        scope["fixed"] = {"A": [prefix], "B": [suffixes[1]]}
        scope["options"]["A"] = [option("A", [first, last]) for first, last in [
            (dict(prefix, train="D9"), suffixes[1]), (prefix, dict(suffixes[1], price=10001)),
            (prefix, dict(suffixes[1], departure=at(-41)))]] + [option("A", [prefix, s]) for s in suffixes]
        scope.update(closed=False, operations={}, waiting={}, revision=1, version=0, pending=None, id="s",
                     title="去程", impact={}, round=0, blocked=[])
        trip = {"members": {m: {"status": "ACTIVE"} for m in "AB"}}
        tx = Mock(now=int(BASE.timestamp()) - 45*60)
        reconcile(tx, trip, scope)
        self.assertEqual(len(scope["options"]["A"]), 4)
        self.assertEqual(scope["pending"]["paths"][0]["legs"], [prefix, suffixes[1]])
        self.assertEqual(scope["pending"]["capacity"], "UNVERIFIED")
        self.assertNotIn("search", [c.args[2] for c in tx.schedule.call_args_list])

    def test_exhaustive_oracle_and_participant_order(self):
        mismatches = []
        for i, scope in enumerate(examples()):
            before = deepcopy(scope)
            expected = reference(scope)
            answers = solve(scope)
            self.assertEqual(before, scope)
            if [p["digest"] for p in answers[0]] != expected:
                mismatches.append(i)
            scope["participants"].reverse()
            scope["choices"] = dict(reversed(scope["choices"].items()))
            self.assertEqual(answers, solve(scope))
        self.assertEqual(mismatches, [])

    def test_five_members_sparse_and_dense(self):
        for dense in (False, True):
            scope = five_members(dense=dense)
            with patch.object(negotiation, "evaluate", wraps=negotiation.evaluate) as evaluate:
                plans, reason = solve(scope)
            self.assertEqual(reason, "")
            self.assertEqual(len(plans), 3 if dense else 1)
            self.assertLessEqual(evaluate.call_count, 1024)
            if not dense:
                self.assertEqual([p["legs"][0]["train"] for p in plans[0]["paths"]], ["G99"] * 5)

    def test_no_solo_wait_requires_at_least_two_earliest_arrivals(self):
        # 仅 359 分钟这一刻有不同成员同时到站。宽时窗下不能先在前数百个空窗里耗尽预算。
        scope = five_members(dense=False)
        scope["max_gap"] = 900
        for mandate in scope["mandates"].values():
            mandate.update(solo_wait=0, accompanied_wait=900)
        plans, reason = solve(scope)
        self.assertEqual(reason, "")
        self.assertTrue(plans)
        self.assertEqual([p["legs"][0]["train"] for p in plans[0]["paths"]], ["G99"] * 5)
        self.assertEqual(plans[0]["conditions"], [])

    def test_budget_exhaustion_never_releases_a_declined_plan_or_claims_no_solution(self):
        scope = scope_for({"A": [leg(f"G{i}", 5) for i in range(5)], "B": [leg("D1", 5)]})
        scope["declined_plans"] = {reference(scope)[0]: True}
        for budget in ("MAX_COMBINATIONS", "MAX_BRANCHES"):
            with patch.object(negotiation, budget, 1):
                plans, reason = solve(scope)
            self.assertFalse(plans)
            self.assertIn("上限", reason)
            self.assertNotIn("没有可行组合", reason)
