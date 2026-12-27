"""本人候选生成：固定票项边界、相互矛盾的报价及定向复查。只使用离线票务替身。"""

import unittest
from copy import deepcopy
from itertools import permutations
from unittest.mock import AsyncMock

from travel.common import epoch, iso
from travel.mcp_clients import ToolError
from travel.negotiation import option
from travel.personal import PersonalAgent
from travel.planning import rank_paths

DAY = "2032-02-29"
NOW = epoch("2032-02-28T09:30:00+08:00")


def leg(code, depart, arrive, start="郑州东", end="西安北", **overrides):
    return dict(train=code, start=start, end=end, run_date=DAY, stock=4, price=12345, seat="2",
                departure=f"{DAY}T{depart}:00+08:00", arrival=f"{DAY}T{arrive}:00+08:00") | overrides


def scope(fixed=None, **preferences):
    mandate = dict(start="郑州东", seat_type="2", earliest="00:00", latest="23:59", budget=None,
                   prefer_late=False, transfer=True, min_transfer=20, share=True) | preferences
    return dict(mandates={"owner": mandate}, fixed={"owner": fixed or []}, destination="西安北",
                latest="23:59", date=DAY)


def observed(*paths, truncated=True):
    return dict(options=[dict(legs=path) for path in paths], observed_at=iso(NOW),
                coverage="SEARCHED_PAGES_ONLY", truncated=truncated)


class Planning(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rail = AsyncMock()
        self.agent = PersonalAgent(self.rail)

    async def run_once(self, s):
        return await self.agent.run(s, "owner", "demo-only", NOW)

    def test_observation_order_does_not_change_fares_or_ranking(self):
        goal = scope()
        a = leg("G20", "07:10", "10:20")
        b = leg("G21", "07:10", "10:20", price=12344)
        c = leg("G22", "08:20", "09:40")
        paths = [[a], [dict(a, stock=2)], [b], [c]]
        saved = deepcopy(paths)
        for order in permutations(paths):
            result = rank_paths("owner", goal, goal["mandates"]["owner"], [], NOW, order)
            self.assertEqual([(p["legs"][0]["train"], p["legs"][0]["stock"]) for p in result],
                             [("G21", 4), ("G20", 2), ("G22", 4)])
        self.assertEqual(saved, paths)

    def test_invalid_offers_cannot_poison_independent_routes(self):
        goal = scope()
        a, b = leg("G5", "09:30", "11:00"), leg("G6", "10:00", "11:30")
        for fault in ({"price": None}, {"price": 0}, {"price": 1.5}, {"stock": False}, {"stock": 0},
                      {"stock": None}, {"run_date": "2032-03-01"}, {"seat": "WZ"}):
            result = rank_paths("owner", goal, goal["mandates"]["owner"], [], NOW, [[dict(a, **fault)], [b]])
            self.assertEqual(result, [option("owner", [b])])

    async def test_fixed_first_leg_never_expands_query_to_tomorrow(self):
        for eta, transfer in (("23:40", True), ("20:00", False)):
            fixed = [leg("D1", "18:00", eta, end="洛阳龙门", stock=0)]
            result = await self.run_once(scope(fixed, transfer=transfer))
            self.assertEqual((result["options"], result["action"], result["coverage"]),
                             ([], "ASK_USER", "OUTSIDE_MANDATE"))
        self.rail.search.assert_not_awaited()

    async def test_issued_prefix_sets_transfer_station_price_and_sort_reference(self):
        first = leg("D1", "07:00", "08:00", end="洛阳龙门", stock=0)
        suffix = [leg(code, dep, "11:30", start="洛阳龙门", price=price)
                  for code, dep, price in (("G1", "08:20", 1000), ("G2", "09:30", 1100), ("G3", "10:00", 1101))]
        self.rail.search.return_value = observed(*([item] for item in suffix))
        result = await self.run_once(scope([first], prefer_late=True, budget=13445))
        self.rail.search.assert_awaited_once_with("demo-only", date=DAY, start="洛阳龙门", end="西安北",
                                                seat_type="2", transfer=False)
        self.assertEqual([p["legs"] for p in result["options"]], [[first, suffix[1]], [first, suffix[0]]])

    async def test_bounded_refresh_uses_new_quote_not_previous_price(self):
        prior = leg("D3", "08:50", "10:40", price=6000)
        state = scope(transfer=False, budget=6500)
        state["pending"] = {"paths": [option("owner", [prior])]}
        self.rail.search.side_effect = [observed(), observed([dict(prior, price=6501)])]
        result = await self.run_once(state)
        self.assertEqual(result["options"], [])
        self.assertTrue(result["truncated"])
        self.assertEqual(self.rail.search.await_count, 2)
        self.assertEqual(self.rail.search.await_args.kwargs["train_code"], "D3")

    async def test_partial_page_outage_is_not_sold_out(self):
        state = scope(transfer=False)
        state["active"] = {"paths": [option("owner", [leg("G2", "09:12", "11:00")])]}
        self.rail.search.side_effect = [observed(), ToolError("UNAVAILABLE")]
        with self.assertRaisesRegex(ToolError, "UNAVAILABLE"):
            await self.run_once(state)
        self.assertEqual(self.rail.search.await_count, 2)
