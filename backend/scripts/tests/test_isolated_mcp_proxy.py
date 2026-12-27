"""丢包夹具只验证协议边界和计量，不启动服务或真实模型。"""

import json
from pathlib import Path
import sys
import tempfile
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ai/agents"))
from isolated_mcp_proxy import FaultState, rpc_reply


class TransportFault(unittest.TestCase):
    def test_actual_catalog_counts_valid_and_invalid_arguments_without_changing_forwarding(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.json"
            state = FaultState(path, drop_submit=False)
            state.catalog(httpx.Response(200, json={"result": {"tools": [{"name": "get_booking_status",
                "inputSchema": {"type": "object", "properties": {"operationId": {"type": "string"}},
                                "required": ["operationId"], "additionalProperties": False}}]}}))
            for argument in ("private-operation", 3):
                self.assertFalse(state.received("get_booking_status", {"operationId": argument}))
            facts = state.snapshot()
            self.assertEqual((facts["schema_checks"], facts["schema_rejected"], facts["schema_unavailable"]), (2, 1, 0))
            self.assertNotIn("private-operation", path.read_text())
            # 认证错误或非JSON目录要原样交还真实客户端，观察器不能将401改造成502。
            state.catalog(httpx.Response(401, content=b""))
            state.catalog(httpx.Response(200, content=b"not-json"))
            state.received("unlisted-private-tool", {})
            self.assertEqual(state.snapshot()["unknown_tool_calls"], 1)
            self.assertNotIn("private", path.read_text())

    def test_json_and_sse_success_can_be_dropped_only_once(self):
        payload = dict(jsonrpc="2.0", id=1, result={"isError": False, "content": []})
        responses = [httpx.Response(200, json=payload), httpx.Response(200,
            headers={"content-type": "text/event-stream"}, content=("data: " + json.dumps(payload) + "\n\n").encode())]
        for response in responses:
            with self.subTest(media=response.headers["content-type"]), tempfile.TemporaryDirectory() as directory:
                state = FaultState(Path(directory) / "metrics.json")
                self.assertEqual(rpc_reply(response), payload)
                self.assertTrue(state.drop("submit_booking", response))
                self.assertFalse(state.drop("submit_booking", response))
                self.assertEqual(state.snapshot()["dropped_submit_replies"], 1)

    def test_failed_or_unrelated_calls_are_forwarded_and_never_reported_as_a_successful_drop(self):
        with tempfile.TemporaryDirectory() as directory:
            state = FaultState(Path(directory) / "metrics.json")
            for response in (httpx.Response(500, json={}), httpx.Response(200, json={"error": {"code": -1}}),
                             httpx.Response(200, json={"result": {"isError": True}})):
                self.assertFalse(state.drop("submit_booking", response))
            self.assertFalse(state.drop("get_booking_status", httpx.Response(200, json={"result": {}})))
            self.assertEqual(state.snapshot()["dropped_submit_replies"], 0)

    def test_original_operation_is_correlated_without_recording_keys_or_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.json"
            state = FaultState(path)
            state.received("submit_booking", {"operationId": "private-operation", "token": "private-grant"})
            self.assertFalse(state.snapshot()["checked_original"])
            state.received("get_booking_status", {"operationId": "other-private-operation"})
            self.assertFalse(state.snapshot()["checked_original"])
            state.received("get_booking_status", {"operationId": "private-operation"})
            self.assertTrue(state.snapshot()["checked_original"])
            self.assertNotIn("private", path.read_text())


if __name__ == "__main__":
    unittest.main()
