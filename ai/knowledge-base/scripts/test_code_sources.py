"""Use real AST/SQL parsing and frozen source snapshots, with independent project grants."""

import json
import tempfile
import unittest
from pathlib import Path

from kb_access import AccessDenied, AccessStore, bootstrap
from kb_code_extract import mapper_facts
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

    def test_multiline_sql_is_not_decoded_as_a_route_literal(self):
        # 票据批量插入的注解由常量与文本块组成，同次发布仍须包含独立控制器。
        (self.repo / "Batch.java").write_text('''package demo;
interface Batch {
    @Insert(PREFIX + """
        (#{id}, #{name})
        """)
    int insert(Ticket ticket);
}''')
        published = self.service.refresh(self.context(), "demo")
        self.assertEqual(published["java_parse_warnings"], 0)
        self.assertEqual(self.code("query_class", query="Batch")["matches"][0]["qualified"], "demo.Batch")
        self.assertEqual(self.code("find_endpoints", query="orders")["matches"][0]["path"], "/orders/{id}")

    def test_language_driver_keeps_table_but_marks_dynamic_sql(self):
        # 索引器只读 XML；即使驱动未安装，也不能把运行时列清单误报为固定列。
        text = XML.replace("</mapper>", '<insert id="save" lang="demo.Driver">'
                           'insert into orders <trim prefix="(" suffix=")"/></insert></mapper>')
        self.assertEqual([(item["table"], item["dynamic"]) for item in mapper_facts(text)["tables"]],
                         [("confirm_order", False), ("orders", True)])

    def test_included_filters_preserve_fixed_tables_and_warn_about_unresolved_sql(self):
        # 互斥条件不能拼成一个可运行的 WHERE；静态列片段本身不应被标为动态。
        xml = """<mapper namespace="demo.Query">
          <sql id="columns">id, name</sql>
          <sql id="filters"><where><if test="a">AND id = #{id}</if></where></sql>
          <sql id="rows">SELECT <include refid="columns"/> FROM station <include refid="filters"/></sql>
          <select id="page"><include refid="rows"/> ORDER BY id</select>
          <select id="all">SELECT <include refid="columns"/> FROM station</select>
          <select id="unknown">SELECT id FROM ${table} <include refid="filters"/></select>
        </mapper>"""
        facts = mapper_facts(xml)
        self.assertEqual([(r["statement"], r["table"], r["dynamic"]) for r in facts["tables"]],
                         [("page", "station", True), ("all", "station", False)])
        self.assertIn("Unresolved dynamic SQL: page", facts["warnings"])

    def test_changes_and_history_use_different_frozen_snapshots(self):
        first = self.service.refresh(self.context(), "demo")
        unchanged = self.service.refresh(self.context(), "demo")
        self.assertEqual(unchanged["state"], "no_change")
        (self.repo / "Orders.java").write_text(JAVA.replace('"first"', '"second"'))
        second = self.service.refresh(self.context(), "demo")
        self.assertNotEqual(first["release_id"], second["release_id"])
        self.assertIn("second", json.dumps(self.code("code_read", path="Orders.java")))
        self.assertIn("first", json.dumps(self.code("code_read", path="Orders.java", release_id=first["release_id"])))

    def test_incremental_release_matches_full_rebuild_after_rename_delete_and_secret_change(self):
        import sqlite3
        from contextlib import closing
        from kb_sources import build_index
        # 包含两类警告的未改文件，及内容相同但路径不同的文件，检查排序和数量。
        (self.repo / "Broken.xml").write_text("<mapper>")
        (self.repo / "Dynamic.xml").write_text('<mapper><select id="bad">SELECT * FROM (</select></mapper>')
        (self.repo / "Gone.js").write_text("removedWord")
        (self.repo / "Other.java").write_text(JAVA.replace("Orders", "Extra").replace("secret", "value"))
        first = self.service.refresh(self.context(), "demo")
        (self.repo / "Gone.js").unlink()
        (self.repo / "OrdersMapper.xml").rename(self.repo / "NewMapper.xml")
        (self.repo / "Orders.java").write_text(JAVA.replace("test-only-secret", "new-only-secret"))
        (self.repo / "Added.js").write_text("addedWord")
        second = self.service.refresh(self.context(), "demo")
        self.assertNotEqual(first["release_id"], second["release_id"])
        self.assertGreater(second["xml_parse_warnings"], 0)
        self.assertGreater(second["sql_parse_warnings"], 0)
        self.assertEqual(self.code("code_search", query="removedWord")["matches"], [])
        self.assertEqual(self.code("code_search", query="addedWord")["matches"][0]["path"], "Added.js")
        self.assertNotIn("new-only-secret", str(self.code("code_read", path="Orders.java")))
        self.assertEqual(self.code("query_table", query="confirm_order")["matches"][0]["file"], "NewMapper.xml")
        files, _, _ = self.service.collect(self.service.configurations()["demo"])
        full = self.root / "full.sqlite"
        counts = build_index(full, files)
        self.assertEqual(counts, {k: second[k] for k in counts})
        with closing(sqlite3.connect(full)) as rebuilt, closing(self.service.open_index(
                self.access.authenticate(self.developer["token"]), "demo")[2]) as published:
            for query in ["* FROM files", "* FROM symbols", "* FROM endpoints", "* FROM tables_map",
                          "path,bm25(code_fts) FROM code_fts WHERE code_fts MATCH 'String OR class' ORDER BY 2"]:
                self.assertEqual(list(rebuilt.execute("SELECT " + query)),
                                 [tuple(r) for r in published.execute("SELECT " + query)])

    def test_corrupt_previous_index_cannot_supply_facts_for_changed_release(self):
        import sqlite3
        from contextlib import closing
        first = self.service.refresh(self.context(), "demo")
        folder = self.service.directory(self.service.list(self.context())[0], first["release_id"])
        with closing(sqlite3.connect(folder / "index.sqlite")) as db, db:
            db.execute("UPDATE tables_map SET table_name='tampered'")
        (self.repo / "Added.js").write_text("changed")
        self.service.refresh(self.context(), "demo")
        self.assertEqual(self.code("query_table", query="tampered")["matches"], [])
        self.assertEqual(len(self.code("query_table", query="confirm_order")["matches"]), 1)
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.code("query_table", query="confirm_order", release_id=first["release_id"])

    def test_project_permission_and_developer_role_are_both_required(self):
        self.service.refresh(self.context(), "demo")
        with self.assertRaises(AccessDenied):
            self.service.query(self.context(), "code_read", {"source_id": "demo", "path": "Orders.java"})
        with self.access.connect() as db:
            db.execute("DELETE FROM project_grants WHERE principal='developer'")
        with self.assertRaises(AccessDenied):
            self.code("code_read", path="Orders.java")

    def test_tool_reads_exact_line_windows_and_rechecks_project_on_each_call(self):
        from jsonschema import ValidationError
        from kb_mcp_transport import ToolService
        # 不同换行符、末尾换行与行号超出文件末尾的语义应与 splitlines 一致。
        (self.repo / "Rows.js").write_text("甲\r\n乙\n\n丙\u2028丁\n")
        release = self.service.refresh(self.context(), "demo")["release_id"]
        tools = ToolService(self.access)
        reader = self.access.authenticate(self.developer["token"])
        def read(**params):
            return tools.call(reader, "code_read", dict(source_id="demo", path="Rows.js", **params))["data"]

        output = read(line_start=2.0, line_end=4.0)
        self.assertEqual(output["lines"], [{"line": 2, "text": "乙"}, {"line": 3, "text": ""}, {"line": 4, "text": "丙"}])
        self.assertEqual(output["release_id"], release)
        self.assertEqual(read(line_start=6)["lines"], [])
        self.assertEqual(read(line_start=5, line_end=1004)["line_end"], 5)
        with self.assertRaisesRegex(ValueError, "line budget"):
            read(line_start=5, line_end=1005)
        with self.assertRaises(ValidationError):
            read(line_start=1.5)
        with self.assertRaises(ValidationError):
            read(project="other")
        with self.access.connect() as db:
            db.execute("DELETE FROM project_grants WHERE principal='developer'")
        with self.assertRaises(AccessDenied):
            read()

    def test_project_revoked_during_lookup_never_returns_found_or_missing(self):
        from unittest.mock import patch
        from kb_mcp_transport import ToolService
        self.service.refresh(self.context(), "demo")
        tools = ToolService(self.access)
        original = tools.sources.open_index
        def revoke_after_open(*args):
            result = original(*args)
            # 使用另一个连接模拟索引打开后管理员撤权，避免只测试请求开始时的权限。
            with AccessStore(self.root).connect() as db:
                db.execute("DELETE FROM project_grants WHERE principal='developer'")
            return result

        for name in ("Orders.java", "Missing.java"):
            self.access.grant_project("developer", "demo", "read")
            ctx = self.access.authenticate(self.developer["token"])
            with patch.object(tools.sources, "open_index", side_effect=revoke_after_open), self.assertRaises(AccessDenied):
                tools.call(ctx, "code_read", {"source_id": "demo", "path": name})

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

    def test_git_batch_preserves_binary_boundaries_skip_order_and_unusual_paths(self):
        import subprocess
        from kb_sources import MAX_SOURCE_BYTES
        # 多个相同 blob 跨过 8 MiB，正文与路径都可以含有协议分隔符。
        large = b"\n" * MAX_SOURCE_BYTES
        for i in range(5):
            (self.repo / f"{i}.js").write_bytes(large)
        (self.repo / "a\n\tb.js").write_text("甲\n乙")
        (self.repo / "empty.js").write_bytes(b"")
        (self.repo / "bad.js").write_bytes(b"\xff")
        (self.repo / "huge.js").write_bytes(large + b"x")
        (self.repo / "test_ignored.js").write_text("ignored")
        for args in (["init", "--initial-branch=main"], ["add", "."],
                     ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "batch"]):
            subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True)
        source = {"prefixes": [""], "id": "demo", "kind": "git", "url": self.repo.as_uri()}
        files, _, skipped = self.service.collect(source)
        local, _, ignored = self.service.collect(dict(source, kind="workspace", path=str(self.repo)))
        self.assertEqual(files, local)
        self.assertEqual(list(files), list(local))
        self.assertEqual(skipped, ignored)
        self.assertEqual(skipped, ["bad.js", "huge.js"])
        self.assertEqual(files["a\n\tb.js"], "甲\n乙")
        self.assertEqual(files["empty.js"], "")
        self.assertEqual(len(files["4.js"]), MAX_SOURCE_BYTES)

    def test_invalid_git_batch_stops_publication(self):
        from unittest.mock import patch
        from kb_sources import DependencyUnavailable, git_blobs
        tree = b"100644 blob 0123 4\tfile.js\0"
        for response in (b"0123 missing\n", b"0123 blob 4\nabc\n", b"0123 blob 4\nabcd\nextra"):
            with patch("kb_sources.git", side_effect=[tree, response]), self.assertRaises(DependencyUnavailable):
                list(git_blobs(self.root, "commit", lambda path: True))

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
