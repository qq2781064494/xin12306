"""离线协议测试：保留项目锁定的官方 MCP SDK，只替换 HTTP 传输。"""

import asyncio
import json
import ssl
import unittest
from functools import partial
from unittest.mock import patch

import httpx

from travel.budget import metered
from travel.mcp_clients import KnowledgeClient, MemoClient, TicketingClient, ToolError, _code, recheck_leg
from travel.booking_client import BookingClient


RAIL = "tmcp_" + "X" * 43
KB = "kb_" + "a" * 32 + "." + "Y" * 43
MEMO = "memo_" + "Z" * 32
QUERY = dict(date="2031-01-02", start="武昌", end="长沙", seat_type="2", transfer=False)
ORIGIN = "http://127.0.0.1:8005"


def tool(name, fields, *, rail=False):
    properties = {
        key: {"type": "integer" if key in ("limit", "page", "size", "passengers") else "string"}
        for key in fields.split()
    }
    item = {
        "name": name, "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {"type": "object", "properties": properties, "additionalProperties": False},
    }
    if rail:
        item["outputSchema"] = {"type": "object", "required": [
            "schemaVersion", "traceId", "observedAt", "sourceMode", "status", "data", "nextAction",
        ]}
    return item


def rail(items, *, journeys=False):
    return {
        "schemaVersion": "1.0", "traceId": "trace", "observedAt": "2031-01-01T11:55:01Z",
        "sourceMode": "PROJECT_SIMULATED", "status": "OK" if items else "NO_MATCHES",
        "data": {"items": items, "hasMore": journeys, "jointReservation": False,
                 "inventoryUpdatedAt": "2031-01-01T11:54:58Z" if journeys else None,
                 "coverage": "RECOMMENDATIONS_ONLY" if journeys else "SEARCHED_PAGES_ONLY"},
        "nextAction": "RECHECK_BEFORE_BOOKING",
    }


def direct():
    return {
        "ticketId": "9007199254740993", "trainCode": "D1", "runDate": "2031-01-01",
        "start": "武昌", "end": "长沙", "departureDateTime": "2031-01-02T00:31+08:00",
        "arrivalDateTime": "2031-01-02T03:00+08:00", "inventoryUpdatedAt": None,
        "offers": [{"seatType": "2", "unitPriceCents": 12345, "currency": "CNY", "remaining": 2,
                    "canAccommodate": True, "quotable": True}],
    }


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_loopback_http_skips_roots_without_disabling_verification(self):
        # MockTransport 会绕过 HTTPX 的证书加载；这里打开真实客户端但不发请求。
        with (
            patch("httpx.AsyncClient", wraps=httpx.AsyncClient) as opened,
            patch("ssl.create_default_context", wraps=ssl.create_default_context) as defaults,
        ):
            contexts = set()
            for origin, token in ((ORIGIN, RAIL), (ORIGIN, "tmcp_" + "B" * 43),
                                  ("http://localhost", RAIL), ("http://[::1]", RAIL)):
                async with TicketingClient(origin)._http(token) as http:
                    ctx = opened.call_args.kwargs["verify"]
                self.assertTrue(ctx.check_hostname)
                self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
                self.assertNotIn(ctx, contexts)
                contexts.add(ctx)
                self.assertFalse(http.follow_redirects)
                self.assertFalse(http.trust_env)
                self.assertTrue(http.is_closed)
            defaults.assert_not_called()
            for origin in ("https://rail.example", "https://localhost"):
                async with TicketingClient(origin)._http(RAIL):
                    self.assertIs(opened.call_args.kwargs.get("verify", True), True)
            self.assertEqual(defaults.call_count, 2)
            with self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
                async with TicketingClient("http://localhost.example")._http(RAIL):
                    self.fail("非回环地址不允许明文 HTTP")


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = "xin12306-ticketing"
        self.tools = [
            tool("search_direct", "date start end trainCode passengers seatType page size", rail=True),
            tool("search_journeys", "date start end passengers seatPolicy limit", rail=True),
        ]
        self.results = {"search_direct": rail([direct()])}
        self.grant = {"memberId": "123", "scopes": ["rail:read"], "expiresAt": "2099-01-01T00:00:00Z"}
        self.calls = []
        self.requests = []
        self.error = None
        self.tool_errors = set()
        self.client = TicketingClient(ORIGIN + "/mcp")
        mock = patch("travel.mcp_clients.httpx.AsyncClient",
                     partial(httpx.AsyncClient, transport=httpx.MockTransport(self.respond)))
        mock.start()
        self.addCleanup(mock.stop)

    async def respond(self, request):
        self.requests.append(request)
        if self.error:
            return httpx.Response(self.error, text="private upstream message")
        if request.method == "GET":
            return httpx.Response(200, json=self.grant)
        rpc = json.loads(request.content)
        method = rpc["method"]
        if method == "initialize":
            result = {"protocolVersion": rpc["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": self.server, "version": "1.0.0"}}
        elif method == "notifications/initialized":
            return httpx.Response(202)
        elif method == "tools/list":
            result = {"tools": self.tools}
        else:
            self.assertEqual(method, "tools/call")
            params = rpc["params"]
            self.calls.append((params["name"], params["arguments"]))
            result = {"structuredContent": self.results[params["name"]], "content": [],
                      "isError": params["name"] in self.tool_errors}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": result})

    async def test_original_operation_missing_survives_the_real_sdk_exception_group(self):
        # 保留真实 SDK/AnyIO 的退出路径；曾将明确 NOT_FOUND 压成 UNAVAILABLE，导致准备永久待核。
        self.tools = [tool("get_booking_status", "operationId", rail=True)]
        self.results["get_booking_status"] = dict(rail([]), status="ERROR", data={"code": "BOOKING_NOT_FOUND"},
                                                  nextAction="RECONCILE_ORIGINAL_OPERATION")
        self.tool_errors.add("get_booking_status")
        with self.assertRaises(ToolError) as caught:
            await BookingClient(ORIGIN + "/mcp").status(RAIL, "a" * 32)
        self.assertEqual(caught.exception.code, "NOT_FOUND")

    def test_missing_status_never_overrides_auth_or_mixed_uncertain_errors(self):
        missing = ExceptionGroup("transport", [ExceptionGroup("nested", [ToolError("NOT_FOUND")])])
        self.assertEqual(_code(missing), "NOT_FOUND")
        self.assertEqual(_code(ExceptionGroup("mixed", [missing, ToolError("AUTH")])), "AUTH")
        self.assertEqual(_code(ExceptionGroup("mixed", [missing, ToolError("INCOMPATIBLE")])), "INCOMPATIBLE")
        self.assertEqual(_code(ExceptionGroup("mixed", [missing, OSError()])), "UNAVAILABLE")

    async def test_delegation_is_same_origin_bound_to_one_member_and_scope(self):
        expiry = await self.client.validate_access(RAIL, "123")
        self.assertEqual(expiry, "2099-01-01T00:00:00+00:00")
        self.assertEqual(str(self.requests[0].url), ORIGIN + "/auth/delegations/current")
        self.assertEqual(self.requests[0].headers["Authorization"], "Bearer " + RAIL)
        for grant in ({"memberId": "456"}, {"scopes": ["rail:read", "orders:read"]},
                      {"expiresAt": "2001-01-01T00:00:00Z"}):
            with patch.dict(self.grant, grant), self.assertRaisesRegex(ToolError, "AUTH"):
                await self.client.validate_access(RAIL, "123")

    async def test_recheck_preserves_exact_run_ticket_id_and_fare(self):
        result = await self.client.search(RAIL, **dict(QUERY, transfer=True), train_code="D1")
        self.assertEqual(self.calls, [("search_direct", {
            "date": "2031-01-02", "start": "武昌", "end": "长沙", "passengers": 1,
            "seatType": "2", "trainCode": "D1", "page": 1, "size": 50,
        })])
        self.assertEqual(result["options"], [{"legs": [{
            "ticket_id": "9007199254740993", "run_date": "2031-01-01", "train": "D1",
            "departure": "2031-01-02T00:31:00+08:00", "arrival": "2031-01-02T03:00:00+08:00",
            "start": "武昌", "end": "长沙", "seat": "2", "price": 12345, "stock": 2,
            "inventory_updated_at": None,
        }]}])
        for request in self.requests:
            self.assertEqual(request.headers["Authorization"], "Bearer " + RAIL)
            self.assertNotIn(RAIL.encode(), request.content)
        with self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
            await self.client.search(RAIL, **QUERY, train_code="D2")

    def signed_leg(self):
        self.tools.append(tool("check_offer", "offerRef", rail=True))
        self.results["search_direct"]["data"]["items"][0]["offers"][0].update(
            offerRef="fresh-offer", capacityRef="fresh-capacity")
        self.results["check_offer"] = dict(rail([direct()]), data=dict(
            status="AVAILABLE", quantity=1, unitPriceCents=12345, totalPriceCents=12345,
            quoteRef="fresh-quote", expiresAt="2031-01-01T12:05:00Z"))
        return dict(train="D1", run_date="2031-01-01", start="武昌", end="长沙", seat="2", price=12345,
                    departure="2031-01-02T00:31:00+08:00", arrival="2031-01-02T03:00:00+08:00",
                    offer_ref="stale-offer")

    async def test_recheck_is_one_session_per_member_but_two_validated_tools(self):
        leg = self.signed_leg()
        other = "tmcp_" + "Z" * 43
        with metered() as budget:
            replies = await asyncio.gather(*(recheck_leg(self.client, token, leg) for token in [RAIL, other]))
        for token in [RAIL, other]:
            methods = [json.loads(r.content)["method"] for r in self.requests
                       if r.headers["Authorization"] == "Bearer " + token]
            self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/list", "tools/call", "tools/call"])
        self.assertEqual([args for method, args in self.calls if method == "check_offer"], [{"offerRef": "fresh-offer"}]*2)
        self.assertEqual((budget.schema_checks, len(budget.tools)), (4, 4))
        for actual, quote in replies:
            self.assertEqual((actual["capacity_ref"], quote["quote_ref"]), ("fresh-capacity", "fresh-quote"))

    async def test_recheck_never_quotes_changed_terms_or_a_different_delegation(self):
        leg = self.signed_leg()
        for change in ({"price": 1}, {"run_date": "2031-01-02"}):
            self.assertEqual(await recheck_leg(self.client, RAIL, dict(leg, **change)), (None, None))
        with self.assertRaisesRegex(ToolError, "AUTH"):
            await recheck_leg(self.client, RAIL, leg, current_token=lambda: "another")
        with metered(mcp_limit=1) as budget, self.assertRaises(ToolError):
            await recheck_leg(self.client, RAIL, leg)
        self.assertEqual((budget.tools, budget.rejected), (["search_direct"], 1))
        self.assertEqual([name for name, args in self.calls], ["search_direct"] * 4)

    async def test_window_closed_skips_inventory_and_records_real_schema_denominator(self):
        self.tools.append(tool("get_search_window", "date start end", rail=True))
        data = {"status": "PENDING_GENERATION", "nextCheckAt": "2031-01-02T00:15:00+08:00"}
        self.results["get_search_window"] = dict(rail([direct()]), data=data)
        with metered() as budget:
            result = await self.client.search(RAIL, **QUERY)
            self.assertEqual(result["next_check"], data["nextCheckAt"])
            self.assertEqual(budget.tools, ["get_search_window"])
            self.assertEqual(budget.schema_checks, 1)
            self.assertEqual(budget.schema_rejected, 0)
            self.tools[-1]["inputSchema"]["properties"]["start"] = {"type": "integer"}
            with self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
                await self.client.search(RAIL, **QUERY)
            self.assertEqual((budget.schema_checks, budget.schema_rejected, len(budget.tools)), (2, 1, 1))

    async def test_group_never_merges_distinct_members_with_same_route(self):
        check = tool("check_group_capacity", "combinations", rail=True)
        check["inputSchema"]["properties"]["combinations"] = {"type": "array"}
        self.tools.append(check)
        fact = dict(combinationId="selected", status="INFEASIBLE", demandCount=2)
        self.results["check_group_capacity"] = dict(rail([direct()]), data=dict(items=[fact]))
        self.assertEqual(await self.client.capacity(RAIL, ["same", "same"]), "INFEASIBLE")
        refs = self.calls[0][1]["combinations"][0]["demands"]
        self.assertNotEqual(refs[0]["demandRef"], refs[1]["demandRef"])
        fact["demandCount"] = 1
        with self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
            await self.client.capacity(RAIL, ["same", "same"])

    async def test_only_same_station_single_transfer_with_requested_seats(self):
        # 票务推荐的默认一等座与本人指定二等座价格不同；两程必须都能按本人席别报价。
        offers = [{"code": code, "unitPriceCents": price, "currency": "CNY",
                   "remaining": 1, "bookingSupported": code != "WZ"}
                  for code, price in [("WZ", 90), ("1", 9000), ("2", 5000)]]
        first = {"ticketId": "11", "trainCode": "D2", "runDate": "2031-01-02",
                 "start": "武昌", "end": "岳阳", "departureDate": "2031-01-02", "arrivalDate": "2031-01-03",
                 "startTime": "23:30:00", "endTime": "00:40:00", "selectedSeatType": "1", "offers": offers}
        last = dict(first, ticketId="12", trainCode="G3", start="岳阳", end="长沙",
                    departureDate="2031-01-03", startTime="01:20:00", endTime="03:00:00")
        items = [{"transferCount": 1, "legs": [first, leg]} for leg in (
            last, dict(last, start="岳阳东"), dict(last, startTime="00:30:00"), dict(last, offers=offers[:2]),
        )]
        items.append({"transferCount": 0, "legs": [first]})
        self.results.update(search_direct=rail([]), search_journeys=rail(items, journeys=True))
        result = await self.client.search(RAIL, **dict(QUERY, transfer=True))
        self.assertEqual([name for name, _ in self.calls], ["search_direct", "search_journeys"])
        self.assertEqual(self.calls[-1][1]["seatPolicy"], "SEATED_ONLY")
        self.assertEqual(len(result["options"]), 1)
        self.assertEqual([leg["price"] for leg in result["options"][0]["legs"]], [5000, 5000])
        self.assertEqual(result["options"][0]["legs"][1]["inventory_updated_at"], "2031-01-01T11:54:58+00:00")
        self.assertTrue(result["truncated"])
        self.assertIn("RECOMMENDATIONS_ONLY", result["coverage"])

    async def test_filtered_or_incomplete_inventory_is_not_an_offer(self):
        rows = [direct() for _ in range(4)]
        rows[0]["offers"][0]["remaining"] = 0
        rows[1]["offers"][0]["unitPriceCents"] = None
        rows[2]["offers"][0]["canAccommodate"] = False
        rows[3]["arrivalDateTime"] = None
        self.results["search_direct"] = rail(rows)
        result = await self.client.search(RAIL, **QUERY)
        self.assertEqual(result["options"], [])
        self.assertEqual(result["coverage"], "SEARCHED_PAGES_ONLY")
        rows[0]["offers"][0]["remaining"] = True
        with self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
            await self.client.search(RAIL, **QUERY)

    async def test_wrong_server_missing_read_only_or_changed_schema_block_call(self):
        self.server = "xin12306-knowledge"
        with self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
            await self.client.search(RAIL, **QUERY)
        self.server = "xin12306-ticketing"
        for change in ({"annotations": {"readOnlyHint": False}}, {"outputSchema": None},
                       {"inputSchema": {"type": "object", "properties": {}}}):
            with patch.dict(self.tools[0], change), self.assertRaisesRegex(ToolError, "INCOMPATIBLE"):
                await self.client.search(RAIL, **QUERY)
        self.assertEqual(self.calls, [])

    async def test_transport_errors_do_not_leak_details_or_turn_into_empty_inventory(self):
        for status, code in [(401, "AUTH"), (403, "AUTH"), (503, "UNAVAILABLE")]:
            self.error = status
            with self.assertRaises(ToolError) as caught:
                await self.client.search(RAIL, **QUERY)
            self.assertEqual(str(caught.exception), code)
        self.assertEqual(self.calls, [])

    async def test_timeout_and_member_isolation(self):
        with self.assertRaisesRegex(ToolError, "UNAVAILABLE"):
            await TicketingClient(ORIGIN + "/mcp", timeout=0).search(RAIL, **QUERY)
        self.requests.clear()
        other = "tmcp_" + "B" * 43
        await asyncio.gather(self.client.search(RAIL, **QUERY), self.client.search(other, **QUERY))
        self.assertCountEqual([r.headers["authorization"] for r in self.requests],
                              ["Bearer " + RAIL] * 4 + ["Bearer " + other] * 4)

    async def test_memo_requires_binding_and_rejects_another_private_session(self):
        args = dict(member_id="123", session_id="mine", query="偏好")
        with self.assertRaisesRegex(ToolError, "UNAVAILABLE"):
            await MemoClient(ORIGIN + "/mcp").search(MEMO, **args)
        self.assertFalse(self.requests)
        self.server = "memo"
        self.tools = [tool("memo_memory_search", "user_id query session_id limit")]
        item = {"memory_id": 1, "content": "靠窗", "user_id": "123", "session_id": "other"}
        self.results["memo_memory_search"] = {
            "tool": "memo_memory_search", "user_id": "123", "session_id": "mine", "items": [item],
        }
        client = MemoClient(ORIGIN + "/mcp", subject_bound=True)
        with self.assertRaisesRegex(ToolError, "AUTH"):
            await client.search(MEMO, **args)
        item["session_id"] = "mine"
        self.assertEqual(await client.search(MEMO, **args), [{"memory_id": "1", "content": "靠窗"}])

    async def test_kb_uses_only_authorized_evidence_and_no_foreign_token(self):
        client = KnowledgeClient(ORIGIN + "/mcp/")
        args = dict(space="rail", question="换乘间隔", member_id="123")
        with self.assertRaisesRegex(ToolError, "AUTH"):
            await client.ask(RAIL, **args)
        self.assertFalse(self.requests)
        self.server = "xin12306-knowledge"
        self.tools = [tool("db_query", "query_id"), tool("kb_ask", "space question"), tool("kb_identity", "space")]
        self.results["kb_identity"] = {"status": "ok", "data": {"member_id": "123", "space": "rail"}}
        with self.assertRaisesRegex(ToolError, "AUTH"):
            await client.ask(KB, **dict(args, member_id="456"))
        self.assertEqual(self.calls, [("kb_identity", {"space": "rail"})])
        ref = {"document_id": "doc", "version_id": "v1", "evidence_id": "e1"}
        data = {**args, "release_id": "r1", "action": "evidence_only",
                "citations": [{**ref, "sources": [{"source_id": "v1", "quote": "原文"}]}]}
        self.results["kb_ask"] = {
            "status": "ok", "execution": {"degraded": False}, "data": data,
            "grounding": {"searched_scope": {"space": "rail"}, "evidence_anchors": ["e1"]},
        }
        self.assertEqual(await client.ask(KB, **args), {
            "coverage": "unverified", "release_id": "r1", "citations": [{**ref, "quote": "原文"}],
        })
        data["citations"].clear()
        self.assertEqual((await client.ask(KB, **args))["citations"], [])
        data["space"] = "other"
        with self.assertRaisesRegex(ToolError, "AUTH"):
            await client.ask(KB, **args)
        self.assertEqual([name for name, _ in self.calls], ["kb_identity"] + ["kb_identity", "kb_ask"] * 3)
