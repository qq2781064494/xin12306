"""Configured source snapshots, checked publication and scoped code lookup."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from collections import OrderedDict
from contextlib import closing
from pathlib import Path, PurePosixPath
from uuid import uuid4
from threading import RLock

from kb_access import AccessDenied
from kb_business_queries import DependencyUnavailable
from kb_code_extract import java_facts, mapper_facts
from kb_core import identifier

SOURCE_SCHEMA = """CREATE TABLE IF NOT EXISTS code_sources (
 id TEXT PRIMARY KEY,project TEXT NOT NULL,config_ref TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,
 interval_seconds INTEGER NOT NULL,next_run REAL NOT NULL DEFAULT 0,
 last_seen TEXT,last_indexed TEXT,last_published TEXT,release_id TEXT,last_checked REAL,last_error TEXT)"""
SCANNER_VERSION = "source-snapshot-1"
VERIFIED = OrderedDict()
VERIFY_LOCK = RLock()


def git(*arguments, cwd=None):
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never", *arguments],
                                cwd=cwd, env=environment, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise DependencyUnavailable("unavailable", "Configured Git source is unavailable") from None
    if result.returncode:
        # Git errors can embed credential-helper output or a credential-bearing URL.
        raise DependencyUnavailable("unavailable", "Configured Git source could not be read")
    return result.stdout


class SourceService:
    def __init__(self, access):
        self.access = access
        self.root = access.root
        with access.connect() as db:
            db.executescript(SOURCE_SCHEMA)
            db.execute("""CREATE TABLE IF NOT EXISTS code_releases (
                source_id TEXT,id TEXT,manifest_hash TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(source_id,id))""")
        from xin_config import current
        if current("knowledge") is not None:
            configs = self.configurations()
            with access.connect() as db:
                for row in db.execute("SELECT id,project,interval_seconds FROM code_sources").fetchall():
                    config = configs.get(row["id"])
                    if config is None:
                        db.execute("UPDATE code_sources SET enabled=0 WHERE id=?", (row["id"],))
                        continue
                    if config["project"] != row["project"]:
                        raise ValueError("Configured source changed its registered project")
                    interval = int(config.get("interval_seconds", 7200))
                    # Keep execution history, leases and published IDs in SQLite. Only the
                    # scheduling policy is projected from the startup configuration.
                    db.execute("UPDATE code_sources SET enabled=?,interval_seconds=?,next_run=CASE WHEN interval_seconds<>? THEN ? ELSE next_run END WHERE id=?",
                        (int(config.get("enabled", True)), interval, interval, time.time()+interval, row["id"]))

    def configurations(self):
        from xin_config import current
        snapshot = current("knowledge")
        if snapshot is not None:
            return {identifier(item["id"]): item for item in snapshot.get("kb.sources", [])}
        # Explicit temporary catalogs in unit tests can retain local fixture files.
        path = self.root / "config" / "source-repositories.json"
        local = path.with_name("source-repositories.local.json")
        if local.is_file():
            path = local
        values = json.loads(path.read_text())["sources"] if path.is_file() else []
        return {identifier(item["id"]): item for item in values}

    def register(self, context, config_ref):
        context.require("sources.manage")
        self.access.revalidate(context)
        config = self.configurations().get(config_ref)
        if not config:
            raise ValueError("Unknown configured source")
        project = identifier(config["project"])
        interval = int(config.get("interval_seconds", 7200))
        if not 60 <= interval <= 604800:
            raise ValueError("Invalid source interval")
        with self.access.connect() as db:
            if db.execute("SELECT 1 FROM code_sources WHERE id=?", (config_ref,)).fetchone():
                self.access.require_project(context, project, refresh=True)
                return {"id": config_ref, "project": project}
            db.execute("INSERT INTO code_sources(id,project,config_ref,interval_seconds) VALUES (?,?,?,?)",
                       (config_ref, project, config_ref, interval))
        self.access.grant_project(context.principal_id, project, "manage")
        self.access.audit(context, "source.register", object_id=config_ref)
        return {"id": config_ref, "project": project}

    def list(self, context):
        self.access.revalidate(context)
        with self.access.connect() as db:
            rows = db.execute("""SELECT s.* FROM code_sources s JOIN project_grants g ON s.project=g.project
                WHERE g.principal=? ORDER BY s.id""", (context.principal_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            if item["release_id"]:
                try:
                    self.verify_snapshot(item, item["release_id"])
                    manifest = self.manifest(item, item["release_id"])
                    item["counts"] = manifest["counts"]
                    item["facts_coverage"] = manifest.get("facts_coverage", {})
                except (OSError, ValueError):
                    item["last_error"] = "Published source snapshot failed integrity checking"
            result.append(item)
        return result

    def source(self, context, source_id, *, refresh=False):
        self.access.revalidate(context)
        with self.access.connect() as db:
            row = db.execute("SELECT * FROM code_sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            raise AccessDenied()
        self.access.require_project(context, row["project"], refresh=refresh)
        if refresh:
            if not context.capabilities & {"sources.manage", "sources.refresh"}:
                raise AccessDenied()
        else:
            context.require("code.read")
        return dict(row)

    def collect(self, config):
        """Read a workspace or a managed bare mirror; never merge/reset the user's checkout."""
        prefixes = tuple(config.get("prefixes", [""]))
        suffixes = set(config.get("suffixes", [".java", ".xml", ".sql", ".vue", ".js", ".ts"]))
        excluded = {".git", "node_modules", "target", "dist", "runtime", "library", "references"}
        files, skipped = {}, []
        if config.get("kind") == "git":
            branch = config.get("branch", "main")
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}", branch) or ".." in branch:
                raise ValueError("Invalid configured branch")
            mirror = self.root / "runtime" / "repos" / (identifier(config["id"]) + ".git")
            mirror.parent.mkdir(parents=True, exist_ok=True)
            if not mirror.exists():
                git("init", "--bare", str(mirror))
            git("fetch", "--no-tags", "--", config["url"], "refs/heads/" + branch + ":refs/kb/current", cwd=mirror)
            commit = git("rev-parse", "refs/kb/current", cwd=mirror).decode().strip()
            paths = git("ls-tree", "-r", "--name-only", "-z", commit, cwd=mirror).decode().split("\0")
            def read(path):
                spec = commit + ":" + path
                if int(git("cat-file", "-s", spec, cwd=mirror)) > 2 * 1024 * 1024:
                    raise ValueError("Source file exceeds parser budget")
                return git("show", spec, cwd=mirror)
        elif config.get("kind") == "workspace":
            directory = (self.root / config["path"]).resolve()
            if not directory.is_dir():
                raise ValueError("Configured workspace is unavailable")
            if (directory / ".git").exists():
                paths = git("ls-files", "--cached", "--others", "--exclude-standard", "-z", cwd=directory).decode().split("\0")
            else:
                paths = []
                for parent, names, names_files in os.walk(directory):
                    names[:] = [n for n in names if n not in excluded]
                    paths.extend(str((Path(parent)/name).relative_to(directory)) for name in names_files)
            def read(path):
                candidate = directory / path
                if candidate.is_symlink() or not candidate.resolve().is_relative_to(directory):
                    raise ValueError("Source symlinks are not allowed")
                stat = candidate.stat()
                if stat.st_size > 2 * 1024 * 1024:
                    raise ValueError("Source file exceeds parser budget")
                raw = candidate.read_bytes()
                after = candidate.stat()
                if (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size) != (after.st_mtime_ns, after.st_ctime_ns, after.st_size):
                    raise DependencyUnavailable("unavailable", "Source changed while snapshotting")
                return raw
            commit = "workspace"
        else:
            raise ValueError("Unknown configured source type")
        for path in sorted(set(paths)):
            pure = PurePosixPath(path)
            if (not path or pure.is_absolute() or ".." in pure.parts or set(pure.parts) & excluded
                    or not path.startswith(prefixes) or pure.suffix not in suffixes
                    or pure.name.startswith(".env") or "src/test" in path or pure.name.startswith("test_")):
                continue
            if len(files) >= 20000:
                raise ValueError("Source exceeds the file budget")
            try:
                files[path] = read(path).decode("utf-8")
            except (UnicodeError, FileNotFoundError, ValueError):
                skipped.append(path)
        minimum = int(config.get("minimum_files", 1))
        if minimum < 1:
            raise ValueError("Configured minimum_files must be positive")
        if "allow_large_delete" in config and type(config["allow_large_delete"]) is not bool:
            raise ValueError("allow_large_delete must be a boolean")
        if len(files) < minimum:
            raise ValueError("G0 blocked: source contains too few readable files")
        return files, commit, skipped

    def refresh(self, context, source_id):
        row = self.source(context, source_id, refresh=True)
        config = self.configurations()[row["config_ref"]]
        if config["project"] != row["project"]:
            raise ValueError("Source project changed; register a new source identity")
        files, commit, skipped = self.collect(config)
        identity = {key: config.get(key) for key in ("id", "project", "kind", "path", "url", "branch", "prefixes", "suffixes")}
        fingerprint = hashlib.sha256(json.dumps([SCANNER_VERSION, identity, sorted(files.items())], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        current = time.time()
        with self.access.connect() as db:
            db.execute("UPDATE code_sources SET last_seen=?,last_checked=?,next_run=?,last_error=NULL WHERE id=?",
                       (fingerprint, current, current+row["interval_seconds"], source_id))
        if fingerprint == row["last_published"]:
            try:
                self.verify_snapshot(row, row["release_id"])
            except (OSError, ValueError):
                self.access.audit(context, "source.rebuild_invalid_snapshot", object_id=source_id)
            else:
                return {"source_id": source_id, "state": "no_change", "release_id": row["release_id"]}
        releases = self.root / "projects" / row["project"] / "sources" / source_id / "releases"
        releases.mkdir(parents=True, exist_ok=True)
        release_id = "code-" + uuid4().hex
        with tempfile.TemporaryDirectory(dir=releases) as temp:
            staging = Path(temp) / "snapshot"
            staging.mkdir()
            counts = build_index(staging / "index.sqlite", files)
            with self.access.connect() as db:
                db.execute("UPDATE code_sources SET last_indexed=? WHERE id=?", (fingerprint, source_id))
            manifest = {"source_id": source_id, "project": row["project"], "fingerprint": fingerprint,
                        "revision": commit, "includes_uncommitted": commit == "workspace", "counts": counts,
                        "skipped_files": skipped, "scanner": SCANNER_VERSION, "created": current,
                        "index_hash": digest(staging / "index.sqlite"),
                        "facts_coverage": {"java": "AST classes/methods/controller mappings", "xml": "MyBatis literal table mappings",
                                           "vue_js_ts_sql": "file text only; UI/call/DDL semantic indexing pending"}}
            if row["release_id"]:
                old = self.manifest(row, row["release_id"])
                if counts["files"] < old["counts"]["files"] * .5 and not config.get("allow_large_delete"):
                    raise ValueError("G0 blocked: more than half the source files disappeared")
            (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
            manifest_hash = digest(staging / "manifest.json")
            if config.get("kind") == "workspace" and self.collect(config)[0] != files:
                raise DependencyUnavailable("unavailable", "Workspace changed during index construction")
            self.access.revalidate(context)
            self.access.require_project(context, row["project"], refresh=True)
            staging.rename(releases / release_id)
        with self.access.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.access.revalidate(context)
            self.access.require_project(context, row["project"], refresh=True)
            current_row = db.execute("SELECT release_id,last_published FROM code_sources WHERE id=?", (source_id,)).fetchone()
            # A late worker cannot replace a newer snapshot or stamp the same content twice.
            if current_row["release_id"] != row["release_id"]:
                if current_row["last_published"] == fingerprint:
                    return {"source_id": source_id, "state": "no_change", "release_id": current_row["release_id"]}
                raise DependencyUnavailable("unavailable", "Another source publication completed; retry")
            db.execute("INSERT INTO code_releases VALUES (?,?,?,?)", (source_id, release_id, manifest_hash, current))
            db.execute("UPDATE code_sources SET last_indexed=?,last_published=?,release_id=? WHERE id=?",
                       (fingerprint, fingerprint, release_id, source_id))
        self.access.audit(context, "source.publish", object_id=source_id)
        return {"source_id": source_id, "state": "published", "release_id": release_id, **counts}

    def directory(self, row, release_id):
        identifier(release_id)
        return self.root / "projects" / row["project"] / "sources" / row["id"] / "releases" / release_id

    def manifest(self, row, release_id):
        return json.loads((self.directory(row, release_id) / "manifest.json").read_text())

    def open_index(self, context, source_id, release_id=None):
        row = self.source(context, source_id)
        release_id = release_id or row["release_id"]
        if not release_id:
            raise DependencyUnavailable("unavailable", "Source has no published snapshot")
        folder = self.verify_snapshot(row, release_id)
        db = sqlite3.connect((folder / "index.sqlite").resolve().as_uri()+"?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return row, release_id, db

    def verify_snapshot(self, row, release_id):
        folder = self.directory(row, release_id)
        with self.access.connect() as control:
            recorded = control.execute("SELECT manifest_hash FROM code_releases WHERE source_id=? AND id=?", (row["id"], release_id)).fetchone()
        if not recorded:
            raise ValueError("Unknown published source snapshot")
        paths = [folder / "manifest.json", folder / "index.sqlite"]
        signature = tuple((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for s in (p.stat() for p in paths))
        key = (str(folder.resolve()), recorded[0])
        with VERIFY_LOCK:
            if VERIFIED.get(key) != signature:
                manifest = self.manifest(row, release_id)
                if digest(paths[0]) != recorded[0] or digest(paths[1]) != manifest["index_hash"]:
                    raise ValueError("Source snapshot integrity check failed")
                VERIFIED[key] = signature
                VERIFIED.move_to_end(key)
                while len(VERIFIED) > 32:
                    VERIFIED.popitem(last=False)
        return folder

    def query(self, context, tool, arguments):
        source_id = arguments["source_id"]
        row, release, db = self.open_index(context, source_id, arguments.get("release_id"))
        try:
            if tool == "code_read":
                path = arguments["path"]
                result = db.execute("SELECT text FROM files WHERE path=?", (path,)).fetchone()
                if not result:
                    return {"found": False, "source_id": source_id, "release_id": release,
                            "reason": "not_indexed_in_this_snapshot"}
                start, end = arguments.get("line_start", 1), arguments.get("line_end", 120)
                if not 1 <= start <= end or end-start >= 1000:
                    raise ValueError("Invalid source line budget")
                lines = result[0].splitlines()
                data = {"path": path, "line_start": start, "line_end": min(end, len(lines)),
                        "lines": [{"line": n+1, "text": line} for n, line in enumerate(lines) if start <= n+1 <= end],
                        "redaction": "credential_literals", "found": True}
            elif tool in {"find_endpoints", "find_source_endpoints"}:
                query = arguments["query"]
                rows = db.execute("SELECT * FROM endpoints WHERE path LIKE ? OR symbol LIKE ? LIMIT 30", ("%"+query+"%", "%"+query+"%"))
                data = {"matches": [dict(r) for r in rows], "path_scope": "controller_relative"}
            elif tool == "query_class":
                query = arguments["query"]
                data = {"matches": [dict(r) for r in db.execute("SELECT * FROM symbols WHERE kind='class' AND (name=? OR qualified=?) LIMIT 30", (query, query))]}
            elif tool == "query_table":
                data = {"matches": [dict(r) for r in db.execute("SELECT * FROM tables_map WHERE table_name=? LIMIT 50", (arguments["query"],))]}
            else:
                terms = re.findall(r"\w+", arguments["query"], re.UNICODE)[:20]
                expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
                rows = db.execute("SELECT path FROM code_fts WHERE code_fts MATCH ? ORDER BY bm25(code_fts) LIMIT 20", (expression,)) if expression else []
                data = {"matches": [{"path": r[0], "ref": {"source_id": source_id, "release_id": release, "path": r[0]}} for r in rows]}
            self.access.revalidate(context)
            self.access.require_project(context, row["project"])
            locations = ([{"path": data["path"], "line": data["line_start"]}]
                         if tool == "code_read" else data.get("matches", []))
            anchors = []
            for item in locations:
                path = item.get("file", item.get("path"))
                if path:
                    line = item.get("line", item.get("line_start"))
                    anchors.append(f"code:{source_id}@{release}:{path}" + (f"#L{line}" if line else ""))
            return {**data, "source_id": source_id, "project": row["project"], "release_id": release,
                    "coverage": "static_source_only", "evidence_anchors": anchors}
        finally:
            db.close()


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            h.update(block)
    return h.hexdigest()


def redact(text):
    # Preserve line numbering; do not index plaintext credential literals found in source code.
    keys = r"password|secret|api_key|apiKey|access_token|accessToken|client_secret|clientSecret"
    text = re.sub(r'(?im)(\b(?:' + keys + r')\b\s*[:=]\s*)["\'][^"\'\n]+["\']', r'\1"<redacted>"', text)
    text = re.sub(r'(?is)(<property\b(?=[^>]*\bname\s*=\s*["\'](?:' + keys + r')["\'])[^>]*\bvalue\s*=\s*["\'])[^"\']*', r'\1<redacted>', text)
    text = re.sub(r'(?i)([?&](?:password|pwd|token|access_token)=)[^&\s"\']+', r'\1<redacted>', text)
    text = re.sub(r'(?i)([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^@\s/]+@', r'\1<redacted>@', text)
    return text


def build_index(path, files):
    counts = {"files": len(files), "symbols": 0, "endpoints": 0, "table_mappings": 0, "warnings": 0,
              "java_parse_warnings": 0, "sql_parse_warnings": 0, "xml_parse_warnings": 0}
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE files(path TEXT PRIMARY KEY,text TEXT);
            CREATE TABLE symbols(path TEXT,kind TEXT,name TEXT,qualified TEXT,line_start INTEGER,line_end INTEGER,metadata TEXT);
            CREATE TABLE endpoints(method TEXT,path TEXT,symbol TEXT,line INTEGER,file TEXT);
            CREATE TABLE tables_map(table_name TEXT,namespace TEXT,statement TEXT,operation TEXT,dynamic INTEGER,file TEXT);
            CREATE VIRTUAL TABLE code_fts USING fts5(path,text,tokenize='unicode61');""")
        for filename, original in files.items():
            safe = redact(original)
            db.execute("INSERT INTO files VALUES (?,?)", (filename, safe))
            db.execute("INSERT INTO code_fts VALUES (?,?)", (filename, safe))
            if filename.endswith(".java"):
                facts = java_facts(original)
                for symbol in facts["symbols"]:
                    db.execute("INSERT INTO symbols VALUES (?,?,?,?,?,?,?)", (filename, symbol["kind"], symbol["name"],
                        symbol["qualified"], symbol["line_start"], symbol["line_end"], json.dumps(symbol["metadata"])))
                for item in facts["endpoints"]:
                    db.execute("INSERT INTO endpoints VALUES (?,?,?,?,?)", (item["method"], item["path"], item["symbol"], item["line"], filename))
                counts["symbols"] += len(facts["symbols"])
                counts["endpoints"] += len(facts["endpoints"])
                counts["warnings"] += len(facts["warnings"])
                counts["java_parse_warnings"] += len(facts["warnings"])
            elif filename.endswith(".xml"):
                try:
                    facts = mapper_facts(original)
                except Exception:
                    counts["warnings"] += 1
                    counts["xml_parse_warnings"] += 1
                    continue
                for item in facts["tables"]:
                    db.execute("INSERT INTO tables_map VALUES (?,?,?,?,?,?)", (item["table"], item["namespace"], item["statement"],
                        item["operation"], item["dynamic"], filename))
                counts["table_mappings"] += len(facts["tables"])
                counts["warnings"] += len(facts["warnings"])
                counts["sql_parse_warnings"] += len(facts["warnings"])
    return counts
