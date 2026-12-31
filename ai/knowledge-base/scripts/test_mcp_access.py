"""Exercise authenticated HTTP/MCP and real isolated data, including cross-user failures."""

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from kb_access import AccessDenied, AccessStore, bootstrap
from kb_business_queries import self_query
from kb_core import ROOT

sys.path.insert(0, str(ROOT))


class MultiUserTest(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from document_server import create_app
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.admin = bootstrap(self.root)
        self.access = AccessStore(self.root)
        self.client = TestClient(create_app(self.root), headers=self.headers(self.admin))
        self.client.__enter__()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.post("/kb-api/spaces/team").raise_for_status()
        self.tokens = {}
        for name, member in [("alice", "101"), ("bob", "202")]:
            self.access.create_principal(name, member_id=member)
            self.access.grant_space(name, "team", "write")
            self.tokens[name] = self.access.issue(name)

    @staticmethod
    def headers(credential):
        return {"Authorization": "Bearer " + credential["token"]}

    def context(self, name):
        return self.access.authenticate(self.tokens[name]["token"])

    def upload(self, name, text):
        reply = self.client.post("/kb-api/team/upload", headers=self.headers(self.tokens[name]),
                                 files={"file": (name + ".md", text.encode())})
        reply.raise_for_status()
        return reply.json()

    def publish(self, name, item):
        base = "/kb-api/team"
        job = self.client.post(base + f"/versions/{item['id']}/prepare", json={},
                               headers=self.headers(self.tokens[name])).json()["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = next(j for j in self.client.get(base + "/jobs").json() if j["id"] == job)
            if state["status"] not in {"queued", "running"}:
                break
            time.sleep(.01)
        self.assertEqual(state["status"], "complete", state)
        run = json.loads(state["result"])["run_id"]
        self.client.post(base + f"/runs/{run}/check").raise_for_status()
        self.client.post(base + f"/runs/{run}/publish").raise_for_status()
        return run

    def test_missing_auth_and_private_files_drafts_dedup_are_denied(self):
        item = self.upload("alice", "# Private\n\nALPHA-111 internal material.")
        self.assertEqual(self.client.get("/kb-api/spaces", headers={"Authorization": ""}).status_code, 401)
        bob = self.headers(self.tokens["bob"])
        self.assertEqual(self.client.get("/kb-api/team/documents", headers=bob).json(), [])
        self.assertEqual(self.client.get(f"/kb-api/team/versions/{item['id']}/raw", headers=bob).status_code, 403)
        self.assertEqual(self.client.get("/kb-api/team/versions/unknown/raw", headers=bob).status_code, 403)
        duplicate = self.client.post("/kb-api/team/upload", headers=bob,
            files={"file": ("copy.md", b"# Private\n\nALPHA-111 internal material.")})
        self.assertEqual(duplicate.status_code, 403)
        self.assertNotIn(item["id"], duplicate.text)

    def test_category_creation_does_not_reveal_private_labels_and_links_are_safe(self):
        item = self.upload("alice", "# Private\n\nPrivate source reference.")
        path = "/kb-api/team/versions/" + item["id"]
        alice, bob = self.headers(self.tokens["alice"]), self.headers(self.tokens["bob"])
        self.client.put(path, headers=alice, json={"category": "PrivateInternalLabel"}).raise_for_status()
        created = self.client.post("/kb-api/team/categories", headers=bob, json={"content": "PublicLabel"})
        created.raise_for_status()
        self.assertNotIn("PrivateInternalLabel", created.text)
        invalid = self.client.put(path, headers=alice, json={"source_url": "javascript:alert(1)"})
        self.assertEqual(invalid.status_code, 422)

    def test_warm_search_and_permission_changes_do_not_leak(self):
        a = self.upload("alice", "# Support\n\nThe support reference is ALPHA-111. See R-17.")
        b = self.upload("bob", "# Support\n\nR-17 support reference is BRAVO-222. Confidential unit price 9371.")
        self.publish("alice", a)
        bob_run = self.publish("bob", b)
        base = "/kb-api/team"
        # Prepare the shared immutable cache with a fully authorized maintenance query first.
        admin = self.client.post(base + "/search", json={"question": "support reference"})
        self.assertIn("BRAVO-222", admin.text)
        for name, own, other in [("alice", "ALPHA-111", "BRAVO-222"), ("bob", "BRAVO-222", "ALPHA-111")]:
            result = self.client.post(base + "/search", headers=self.headers(self.tokens[name]),
                                      json={"question": "support reference"})
            result.raise_for_status()
            self.assertIn(own, result.text)
            self.assertNotIn(other, result.text)
        alice = self.headers(self.tokens["alice"])
        self.assertEqual(self.client.get(base + f"/runs/{bob_run}", headers=alice).status_code, 403)
        self.assertNotIn(bob_run, self.client.get(base + "/jobs", headers=alice).text)
        self.client.put(base + f"/documents/{a['document_id']}/visibility", json={"visibility": "space"}, headers=alice).raise_for_status()
        both = self.client.post(base + "/search", headers=self.headers(self.tokens["bob"]), json={"question": "support reference"})
        self.assertIn("ALPHA-111", both.text)
        self.client.put(base + f"/documents/{a['document_id']}/visibility", json={"visibility": "private"}, headers=alice).raise_for_status()
        hidden = self.client.post(base + "/search", headers=self.headers(self.tokens["bob"]), json={"question": "support reference"})
        self.assertNotIn("ALPHA-111", hidden.text)

    def test_revocation_disabled_accounts_and_reduced_grants_take_effect(self):
        token = self.tokens["alice"]
        self.access.grant_space("alice", "team", "read")
        reply = self.client.post("/kb-api/team/upload", headers=self.headers(token), files={"file": ("x.md", b"# denied")})
        self.assertEqual(reply.status_code, 403)
        self.client.put("/kb-api/admin/principals/alice/state", json={"enabled": False}).raise_for_status()
        self.assertEqual(self.client.get("/kb-api/auth/me", headers=self.headers(token)).status_code, 401)
        self.access.revoke(self.access.authenticate(self.admin["token"]), self.tokens["bob"]["id"])
        self.assertEqual(self.client.get("/kb-api/auth/me", headers=self.headers(self.tokens["bob"])).status_code, 401)

    def test_parallel_document_tools_keep_private_citations_separate(self):
        # 同一个发布版本、同一个搜索词，不同调用人只能得到自己的引文。
        for name, label in [('alice', 'Cedar'), ('bob', 'Elm')]:
            self.publish(name, self.upload(name, f"# Contact\n\nContact {label} for details."))

        def query(name):
            reply = self.mcp(name, "tools/call", {
                "name": "kb_ask", "arguments": {"space": "team", "question": "Contact"}})
            self.assertFalse(reply["result"]["isError"])
            return reply["result"]["structuredContent"]["data"]["citations"]

        names = ["alice", "bob"] * 4
        with ThreadPoolExecutor(max_workers=4) as workers:
            for name, citations in zip(names, workers.map(query, names)):
                self.assertIn("Cedar" if name == "alice" else "Elm", str(citations))
                self.assertNotIn("Elm" if name == "alice" else "Cedar", str(citations))

    def test_nested_access_does_not_commit_a_failed_write_or_reuse_closed_handles(self):
        with self.assertRaisesRegex(ValueError, 'cancel write'):
            with self.access.request_connection(), self.access.connect() as db:
                db.execute("UPDATE principals SET enabled=0 WHERE id='alice'")
                # 内层从独立连接读取已提交值，退出时不能提前提交外层写入。
                self.assertEqual(self.context('alice').principal_id, 'alice')
                raise ValueError('cancel write')
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute('SELECT 1')
        self.assertEqual(self.context('alice').principal_id, 'alice')

    def test_role_downgrade_invalidates_a_previously_visible_mcp_tool(self):
        self.mcp("alice", "tools/list")
        self.client.put("/kb-api/admin/principals/alice/roles", json={"roles": ["operator"]}).raise_for_status()
        names = {row["name"] for row in self.mcp("alice", "tools/list")["result"]["tools"]}
        self.assertNotIn("db_query", names)
        reply = self.mcp("alice", "tools/call", {"name": "db_query", "arguments": {"query_id": "my_passengers"}})
        self.assertTrue(reply["result"]["isError"])

    def test_actor_quotas_and_json_size_budget(self):
        with patch("kb_config.setting", side_effect=lambda key, default=None: 2 if key == "kb.rate.minute" else default):
            headers = self.headers(self.tokens["alice"])
            self.assertEqual(self.client.get("/kb-api/auth/me", headers=headers).status_code, 200)
            self.assertEqual(self.client.get("/kb-api/auth/me", headers=headers).status_code, 200)
            self.assertEqual(self.client.get("/kb-api/auth/me", headers=headers).status_code, 429)
            self.assertEqual(self.client.get("/kb-api/auth/me", headers=self.headers(self.tokens["bob"])).status_code, 200)
        oversized = self.client.post("/kb-api/team/search", headers=self.headers(self.tokens["bob"]),
                                     content=b" " * (1024 * 1024 + 1))
        self.assertEqual(oversized.status_code, 413)

    def business_fixture(self):
        path = self.root / "business.sqlite"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE passenger(id INTEGER,member_id INTEGER,name TEXT,type TEXT)")
            db.executemany("INSERT INTO passenger VALUES (?,?,?,?)", [(1, 101, "Alice", "1"), (2, 202, "Bob", "1")])
        folder = self.root / "config"
        folder.mkdir(exist_ok=True)
        (folder / "business-data.json").write_text(json.dumps({"member": {"driver": "sqlite", "path": str(path)}}))

    def test_concurrent_self_queries_bind_identity_and_reject_override(self):
        self.business_fixture()
        def query(name):
            return self_query(self.root, self.access, self.context(name), "my_passengers")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(query, ["alice", "bob"] * 10))
        self.assertEqual([r["rows"][0]["name"] for r in results], ["Alice", "Bob"] * 10)
        other = self_query(self.root, self.access, self.context("alice"), "my_passengers", {"id": "2"})
        self.assertEqual(other["rows"], [])
        with self.assertRaises(ValueError):
            self_query(self.root, self.access, self.context("alice"), "my_passengers", {"member_id": "202"})
        with self.assertRaises(ValueError):
            self_query(self.root, self.access, self.context("alice"), "SELECT * FROM passenger")
        with sqlite3.connect(self.root / "business.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM passenger").fetchone()[0], 2)

    def mcp(self, name, method, params=None):
        headers = {**self.headers(self.tokens[name]), "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": "2025-11-25"}
        response = self.client.post("/mcp/", headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        response.raise_for_status()
        return response.json()

    def test_real_protocol_tool_list_and_calls_use_request_identity(self):
        self.business_fixture()
        initialized = self.mcp("alice", "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                              "clientInfo": {"name": "integration-test", "version": "1"}})
        self.assertIn("serverInfo", initialized["result"])
        names = {t["name"] for t in self.mcp("alice", "tools/list")["result"]["tools"]}
        self.assertIn("db_query", names)
        self.assertNotIn("code_read", names)
        denied = self.mcp("alice", "tools/call", {"name": "code_read", "arguments": {"path": "secret.java"}})
        self.assertTrue(denied["result"]["isError"])
        def call(name):
            return self.mcp(name, "tools/call", {"name": "db_query", "arguments": {"query_id": "my_passengers"}})
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(call, ["alice", "bob"] * 4))
        self.assertEqual([r["result"]["structuredContent"]["data"]["rows"][0]["name"] for r in replies], ["Alice", "Bob"] * 4)
        invalid = self.mcp("alice", "tools/call", {"name": "db_query", "arguments":
            {"query_id": "my_passengers", "params": {"member_id": "202"}}})
        self.assertTrue(invalid["result"]["isError"])

    def test_member_exchange_uses_validated_identity_not_client_roles(self):
        import jwt
        secret = "isolated-interoperability-test-secret"
        token = jwt.encode({"id": 1234567890123456789, "iat": time.time(), "nbf": time.time()-1,
                            "exp": time.time()+60, "roles": ["kb_admin"]}, secret, algorithm="HS256")
        with patch("kb_http_access.member_secret", return_value=secret):
            reply = self.client.post("/kb-api/auth/exchange", headers={"Authorization": "Bearer " + token})
        reply.raise_for_status()
        context = self.access.authenticate(reply.json()["token"])
        self.assertEqual(context.member_id, "1234567890123456789")
        self.assertNotIn("access.manage", context.capabilities)
        with patch("kb_http_access.member_secret", return_value=""):
            self.assertEqual(self.client.post("/kb-api/auth/exchange", headers={"Authorization": "Bearer invalid"}).status_code, 503)

    def test_member_exchange_reuses_the_previously_granted_account(self):
        import jwt
        secret = "isolated-member-account-binding-fixture"
        token = jwt.encode({"id": 101, "iat": time.time(), "nbf": time.time()-1, "exp": time.time()+60}, secret, algorithm="HS256")
        with patch("kb_http_access.member_secret", return_value=secret):
            reply = self.client.post("/kb-api/auth/exchange", headers={"Authorization": "Bearer " + token})
        reply.raise_for_status()
        self.assertEqual(self.access.authenticate(reply.json()["token"]).principal_id, "alice")


if __name__ == "__main__":
    unittest.main()
