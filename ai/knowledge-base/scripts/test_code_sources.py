"""Use real AST/SQL parsing and frozen source snapshots, with independent project grants."""

import json
import tempfile
import unittest
from pathlib import Path

from kb_access import AccessDenied, AccessStore, bootstrap
from kb_sources import SourceService


JAVA = '''package demo;
@RestController
@RequestMapping("/orders")
public class Orders {
  private String secret = "test-only-secret";
  @GetMapping("/{id}")
  public String find(Long id) { return "first"; }
  public String find(String name) { return name; }
}
'''
XML = '''<?xml version="1.0"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="demo.OrdersMapper"><select id="find">SELECT id,status FROM confirm_order WHERE id=#{id}</select></mapper>'''


class SourceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.admin = bootstrap(self.root)
        self.access = AccessStore(self.root)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "Orders.java").write_text(JAVA)
        (self.repo / "OrdersMapper.xml").write_text(XML)
        (self.repo / ".env").write_text("PRIVATE_PASSWORD=excluded")
        config = self.root / "config"
        config.mkdir()
        (config / "source-repositories.json").write_text(json.dumps({"sources": [{"id": "demo", "project": "demo",
            "kind": "workspace", "path": str(self.repo), "prefixes": [""], "minimum_files": 1}]}))
        self.service = SourceService(self.access)
        self.service.register(self.context(), "demo")
        self.access.create_principal("developer", roles=["developer"])
        self.access.grant_project("developer", "demo", "read")
        self.developer = self.access.issue("developer")

    def context(self):
        return self.access.authenticate(self.admin["token"])

    def code(self, name, **args):
        return self.service.query(self.access.authenticate(self.developer["token"]), name, {"source_id": "demo", **args})

    def test_ast_endpoints_overloads_tables_and_secret_redaction(self):
        published = self.service.refresh(self.context(), "demo")
        self.assertEqual(published["files"], 2)
        endpoints = self.code("find_endpoints", query="orders")["matches"]
        self.assertEqual([(e["method"], e["path"]) for e in endpoints], [("GET", "/orders/{id}")])
        classes = self.code("query_class", query="Orders")["matches"]
        self.assertEqual(classes[0]["qualified"], "demo.Orders")
        self.assertEqual(self.code("query_table", query="confirm_order")["matches"][0]["namespace"], "demo.OrdersMapper")
        content = self.code("code_read", path="Orders.java")
        self.assertNotIn("test-only-secret", json.dumps(content))
        self.assertIn("redacted", json.dumps(content))
        self.assertEqual(self.code("code_search", query="PRIVATE_PASSWORD")["matches"], [])
        with self.service.open_index(self.access.authenticate(self.developer["token"]), "demo")[2] as db:
            methods = [r[0] for r in db.execute("SELECT qualified FROM symbols WHERE kind='method'")]
            self.assertIn("demo.Orders.find(Long)", methods)
            self.assertIn("demo.Orders.find(String)", methods)

    def test_changes_and_history_use_different_frozen_snapshots(self):
        first = self.service.refresh(self.context(), "demo")
        unchanged = self.service.refresh(self.context(), "demo")
        self.assertEqual(unchanged["state"], "no_change")
        (self.repo / "Orders.java").write_text(JAVA.replace('"first"', '"second"'))
        second = self.service.refresh(self.context(), "demo")
        self.assertNotEqual(first["release_id"], second["release_id"])
        self.assertIn("second", json.dumps(self.code("code_read", path="Orders.java")))
        self.assertIn("first", json.dumps(self.code("code_read", path="Orders.java", release_id=first["release_id"])))

    def test_project_permission_and_developer_role_are_both_required(self):
        self.service.refresh(self.context(), "demo")
        with self.assertRaises(AccessDenied):
            self.service.query(self.context(), "code_read", {"source_id": "demo", "path": "Orders.java"})
        with self.access.connect() as db:
            db.execute("DELETE FROM project_grants WHERE principal='developer'")
        with self.assertRaises(AccessDenied):
            self.code("code_read", path="Orders.java")

    def test_tampering_with_both_index_and_manifest_is_rejected(self):
        publication = self.service.refresh(self.context(), "demo")
        self.code("code_read", path="Orders.java")
        row = self.service.list(self.context())[0]
        path = self.service.directory(row, publication["release_id"])
        import sqlite3
        from kb_sources import digest
        with sqlite3.connect(path / "index.sqlite") as db:
            db.execute("UPDATE files SET text='tampered'")
        manifest = json.loads((path / "manifest.json").read_text())
        manifest["index_hash"] = digest(path / "index.sqlite")
        (path / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.code("code_read", path="Orders.java")

    def test_git_fetch_uses_a_separate_bare_mirror(self):
        import subprocess
        def run(*args):
            subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True)
        run("init", "--initial-branch=main")
        run("add", "Orders.java", "OrdersMapper.xml")
        run("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "source fixture")
        config = {"sources": [{"id": "demo", "project": "demo", "kind": "git", "url": self.repo.as_uri(), "branch": "main"}]}
        (self.root / "config" / "source-repositories.json").write_text(json.dumps(config))
        published = self.service.refresh(self.context(), "demo")
        self.assertEqual(published["files"], 2)
        self.assertTrue((self.root / "runtime" / "repos" / "demo.git" / "HEAD").exists())
        self.assertEqual((self.repo / "Orders.java").read_text(), JAVA)

    def test_scheduler_has_refresh_scope_and_cannot_read_code(self):
        self.access.create_principal("scheduler", roles=["scheduler"])
        self.access.grant_project("scheduler", "demo", "refresh")
        credential = self.access.issue("scheduler")
        context = self.access.authenticate(credential["token"])
        self.service.refresh(context, "demo")
        with self.assertRaises(AccessDenied):
            self.service.query(context, "code_read", {"source_id": "demo", "path": "Orders.java"})

    def test_common_configuration_literals_are_not_returned(self):
        from kb_sources import redact
        original = '''<property name="password" value="xml-fixture-value" />
String apiKey = "literal-fixture-value";
String url = "https://fixture:uri-fixture-value@example.invalid/api?password=query-fixture-value";
'''
        safe = redact(original)
        for value in ("xml-fixture-value", "literal-fixture-value", "uri-fixture-value", "query-fixture-value"):
            self.assertNotIn(value, safe)
        self.assertEqual(original.count("\n"), safe.count("\n"))

    def test_concurrent_refreshes_do_not_stamp_identical_content_twice(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        from kb_sources import build_index
        barrier = Barrier(2)
        def synchronized(path, files):
            result = build_index(path, files)
            barrier.wait(timeout=10)
            return result
        with patch("kb_sources.build_index", side_effect=synchronized), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.service.refresh, self.context(), "demo") for _ in range(2)]
            results = [f.result() for f in futures]
        self.assertEqual(sorted(r["state"] for r in results), ["no_change", "published"])
        with self.access.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM code_releases").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
