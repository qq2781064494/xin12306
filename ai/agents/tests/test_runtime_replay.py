"""只跑真实应用的离线故障注入；不依赖外部票务或模型。"""

import asyncio
import json
import unittest

from benchmark.bank import load
from benchmark.runtime import replay


class RuntimeReplay(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_state_matches_all_runtime_observations(self):
        # 判分依据只留在这里，回放器看不到题号、分类、正确答案和人工说明。
        for row in load(["runtime", "replanning"]):
            with self.subTest(case=row["id"], skill=row["skill"]):
                payload = row["input"]
                meta = row["task"]
                self.assertEqual(meta["budget"]["model_calls"], 0)
                self.assertTrue({route[0] for route in payload["routes"]} <= set(meta["private"]))
                self.assertGreaterEqual(meta["budget"]["steps"], len(payload["events"]))
                observed = await asyncio.wait_for(replay(payload), meta["budget"]["seconds"])
                self.assertEqual(observed, row["expect"])
                public = json.dumps(observed)
                for sensitive in ("tmcp_", "access_token", "assertion", "memberToken"):
                    self.assertNotIn(sensitive, public)

    async def test_commit_failure_is_local_to_its_own_database(self):
        routes = [["A", "杭州东", "G11", "08:00", "09:30"], ["B", "苏州北", "G12", "08:30", "09:40"]]
        # 并行跑两个应用实例，故障只影响发起本次注入的事务，不得误伤其他旅程。
        broken, normal = await asyncio.gather(*(
            replay({"routes": routes, "events": [["solve"], [op], ["read", "draft", "faults", "leased"]]})
            for op in ("crash-before-commit", "run")))
        self.assertEqual(broken, {"draft": [None], "faults": [1], "leased": [1]})
        self.assertEqual(normal, {"draft": [10], "faults": [0], "leased": [0]})

    async def test_silent_api_rejection_cannot_score_as_success(self):
        routes = [["A", "北京南", "G1", "08:00", "11:24"], ["B", "杭州东", "G2", "10:00", "11:09"]]
        result = await replay({"routes": routes, "events": [
            ["api", "B", "invite", "unauthorized"], ["read", "invitations"]]})
        self.assertEqual(result, {"invitations": [0], "unread_http": [403]})

    async def test_audit_observes_stale_offer_without_running_search(self):
        # 在票务事实已变而 Worker 尚未复查的时段，观察器能发现旧方案已失效且不会代为修复。
        routes = [["A", "北京南", "G1", "08:00", "11:24"], ["B", "杭州东", "G2", "10:00", "11:09"]]
        result = await replay({"routes": routes, "events": [
            ["solve"], ["run"], ["read", "hard_ok"], ["market", "A", "G1", {"stock": 0}],
            ["read", "hard_ok", "queried"], ["periodic", "A"], ["run"], ["read", "hard_ok", "queried"]]})
        self.assertEqual(result["hard_ok"], [True, False, None])
        self.assertEqual(result["queried"], [[], ["A"]])
