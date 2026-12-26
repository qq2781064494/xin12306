"""Durable, leased background jobs. Handlers are registered code, never caller-provided commands."""

import hashlib
import json
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from kb_access import AccessDenied
from kb_business_queries import DependencyUnavailable
from kb_core import now
from kb_document_icm import prepare
from kb_documents import file_digest, library

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, owner TEXT NOT NULL, credential TEXT NOT NULL,
 payload TEXT NOT NULL, dedup TEXT NOT NULL, state TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 lease_until REAL, available REAL NOT NULL, result TEXT, error TEXT, lease_owner TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS active_task ON tasks(dedup) WHERE state IN ('queued','running');
"""
DOCUMENT_JOBS_SCHEMA = """CREATE TABLE IF NOT EXISTS jobs
    (id TEXT PRIMARY KEY, version_id TEXT, status TEXT, created_at TEXT, result TEXT, error TEXT)"""


class TaskQueue:
    def __init__(self, access):
        self.access = access
        self.handlers = {"document.prepare": self.prepare_document, "backup.create": self.backup,
                         "source.refresh": self.refresh_source}
        self.stopping = threading.Event()
        self.thread = None
        with access.connect() as db:
            db.executescript(SCHEMA)
            if "lease_owner" not in {r[1] for r in db.execute("PRAGMA table_info(tasks)")}:
                db.execute("ALTER TABLE tasks ADD COLUMN lease_owner TEXT")

    def enqueue(self, context, kind, payload):
        self.access.revalidate(context)
        if kind not in self.handlers:
            raise ValueError("Task kind is not implemented")
        if kind == "document.prepare":
            context.require("documents.upload")
            if set(payload) - {"space", "version", "options"}:
                raise ValueError("Invalid prepare task")
            with library(self.access.root, payload["space"]) as catalog:
                self.access.require_document(context, payload["space"],
                    catalog.version(payload["version"])["document_id"], write=True)
        elif kind == "source.refresh":
            if set(payload) != {"source_id"}:
                raise ValueError("Invalid source refresh task")
            from kb_sources import SourceService
            SourceService(self.access).source(context, payload["source_id"], refresh=True)
        else:
            context.require("backup.manage")
            if payload:
                raise ValueError("Backup accepts no caller paths")
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        actor_key = "" if kind == "source.refresh" else context.principal_id
        dedup = hashlib.sha256((actor_key + "\0" + kind + "\0" + encoded).encode()).hexdigest()
        identifier, created = uuid4().hex, time.time()
        self.access.audit(context, "task.enqueue." + kind, space=payload.get("space"))
        with self.access.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id FROM tasks WHERE dedup=? AND state IN ('queued','running')", (dedup,)).fetchone()
            if existing:
                return existing["id"]
            db.execute("""INSERT INTO tasks(id,kind,owner,credential,payload,dedup,state,created,updated,available)
                        VALUES (?,?,?,?,?,?,'queued',?,?,?)""", (identifier, kind, context.principal_id,
                         context.credential_id, encoded, dedup, created, created, created))
        return identifier

    def list(self, context):
        self.access.revalidate(context)
        privileged = "jobs.manage" in context.capabilities
        with self.access.connect() as db:
            rows = db.execute("""SELECT id,kind,owner,state,created,updated,attempts,lease_until,error,payload
                FROM tasks WHERE (? OR owner=?) ORDER BY created DESC LIMIT 100""", (privileged, context.principal_id))
            result = []
            for row in rows:
                payload = json.loads(row["payload"])
                if payload.get("source_id"):
                    from kb_sources import SourceService
                    try:
                        SourceService(self.access).source(context, payload["source_id"], refresh=True)
                    except AccessDenied:
                        continue
                if payload.get("space") and not self.access.space_level(context, payload["space"]):
                    continue
                if (row["owner"] != context.principal_id and payload.get("space")
                        and self.access.space_level(context, payload["space"]) != "manage"):
                    continue
                result.append({k: v for k, v in dict(row).items() if k != "payload"})
            return result

    def retry(self, context, identifier):
        self.access.revalidate(context)
        with self.access.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (identifier,)).fetchone()
        if not row or (row["owner"] != context.principal_id and "jobs.manage" not in context.capabilities):
            raise AccessDenied()
        payload = json.loads(row["payload"])
        if payload.get("source_id"):
            from kb_sources import SourceService
            SourceService(self.access).source(context, payload["source_id"], refresh=True)
        if row["owner"] != context.principal_id and payload.get("space"):
            self.access.require_space(context, payload["space"], manage=True)
        if row["state"] != "failed":
            raise ValueError("Only a failed task can be retried")
        # A retry is a new submission under the current actor and its current permissions.
        task = self.enqueue(context, row["kind"], json.loads(row["payload"]))
        self.access.audit(context, "task.retry", object_id=identifier)
        return task

    def cancel(self, context, identifier):
        self.access.revalidate(context)
        with self.access.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id=?", (identifier,)).fetchone()
            if not row or (row["owner"] != context.principal_id and "jobs.manage" not in context.capabilities):
                raise AccessDenied()
            payload = json.loads(row["payload"])
            if payload.get("source_id"):
                source = db.execute("SELECT project FROM code_sources WHERE id=?", (payload["source_id"],)).fetchone()
                if not source or not context.capabilities & {"sources.manage", "sources.refresh"}:
                    raise AccessDenied()
                self.access.require_project(context, source[0], refresh=True)
            if row["owner"] != context.principal_id and payload.get("space"):
                self.access.require_space(context, payload["space"], manage=True)
            if row["state"] != "queued":
                raise ValueError("Only queued tasks can be cancelled")
            db.execute("UPDATE tasks SET state='cancelled',updated=? WHERE id=?", (time.time(), identifier))
        if row["kind"] == "document.prepare":
            payload = json.loads(row["payload"])
            with library(self.access.root, payload["space"]) as catalog, catalog.db:
                catalog.db.execute(DOCUMENT_JOBS_SCHEMA)
                catalog.db.execute("UPDATE jobs SET status='interrupted',error='Cancelled by user' WHERE id=?", (identifier,))
        self.access.audit(context, "task.cancel", object_id=identifier)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopping.clear()
        self.thread = threading.Thread(target=self.loop, name="knowledge-worker", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=5)

    def loop(self):
        while not self.stopping.is_set():
            try:
                if not self.run_once():
                    self.stopping.wait(.2)
            except Exception:
                # A transient control-DB error cannot silently terminate the worker forever.
                import logging
                logging.getLogger(__name__).exception("Knowledge task queue iteration failed")
                self.stopping.wait(1)

    def run_once(self):
        current = time.time()
        with self.access.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT * FROM tasks WHERE
                (state='queued' AND available<=?) OR (state='running' AND lease_until<?)
                ORDER BY created LIMIT 1""", (current, current)).fetchone()
            if not row:
                return False
            # A new random lease owner prevents a late worker from overwriting a reclaimed job.
            lease_owner = uuid4().hex
            db.execute("UPDATE tasks SET state='running',attempts=attempts+1,updated=?,lease_until=?,lease_owner=? WHERE id=?",
                       (current, current+60, lease_owner, row["id"]))
        heartbeat_stop = threading.Event()

        def heartbeat():
            while not heartbeat_stop.wait(5):
                with self.access.connect() as db:
                    db.execute("UPDATE tasks SET updated=?,lease_until=? WHERE id=? AND lease_owner=? AND state='running'",
                               (time.time(), time.time()+60, row["id"], lease_owner))

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            context = self.access.context_for_credential(row["credential"])
            if context.principal_id != row["owner"]:
                raise AccessDenied()
            result = self.handlers[row["kind"]](context, json.loads(row["payload"]), row["id"])
            self.access.revalidate(context)
            with self.access.connect() as db:
                db.execute("""UPDATE tasks SET state='succeeded',result=?,error=NULL,updated=?,lease_until=NULL
                    WHERE id=? AND lease_owner=? AND state='running'""",
                           (json.dumps(result, ensure_ascii=False), time.time(), row["id"], lease_owner))
        except Exception as error:
            retry = isinstance(error, DependencyUnavailable) and error.status == "unavailable" and row["attempts"] < 2
            with self.access.connect() as db:
                db.execute("""UPDATE tasks SET state=?,error=?,updated=?,lease_until=NULL,available=?
                    WHERE id=? AND lease_owner=? AND state='running'""",
                           ("queued" if retry else "failed", str(error)[:2000], time.time(), time.time()+5, row["id"], lease_owner))
            if row["kind"] == "document.prepare":
                # Failures before a handler starts must also stop the existing UI's queued spinner.
                payload = json.loads(row["payload"])
                with library(self.access.root, payload["space"]) as catalog, catalog.db:
                    catalog.db.execute(DOCUMENT_JOBS_SCHEMA)
                    catalog.db.execute("UPDATE jobs SET status=?,result=NULL,error=? WHERE id=?",
                                       ("queued" if retry else "failed", str(error)[:2000], row["id"]))
        finally:
            heartbeat_stop.set()
            thread.join(timeout=1)
        return True

    def prepare_document(self, context, payload, task_id):
        from kb_parsers import DEFAULT_OPTIONS
        space, version = payload["space"], payload["version"]
        options = payload.get("options", {})
        if set(options) - DEFAULT_OPTIONS.keys():
            raise ValueError("Unknown parser option")
        context.require("documents.upload")
        with library(self.access.root, space) as catalog:
            document = catalog.version(version)["document_id"]
            self.access.require_document(context, space, document, write=True)
            with catalog.db:
                catalog.db.execute(DOCUMENT_JOBS_SCHEMA)
                catalog.db.execute("""INSERT INTO jobs VALUES (?,?,'running',?,NULL,NULL)
                    ON CONFLICT(id) DO UPDATE SET status='running',error=NULL""", (task_id, version, now()))
            try:
                allowed = self.access.visible_documents(context, space, {r[0] for r in catalog.db.execute("SELECT id FROM documents")})
                result = prepare(catalog, version, options=options, document_ids=allowed)
                self.access.revalidate(context)
                with catalog.db:
                    catalog.db.execute("UPDATE jobs SET status='complete',result=? WHERE id=?",
                                       (json.dumps(result, ensure_ascii=False), task_id))
                return result
            except Exception as error:
                with catalog.db:
                    catalog.db.execute("UPDATE jobs SET status='failed',error=? WHERE id=?", (str(error)[:2000], task_id))
                raise

    def refresh_source(self, context, payload, task_id):
        from kb_sources import SourceService
        try:
            return SourceService(self.access).refresh(context, payload["source_id"])
        except Exception as error:
            with self.access.connect() as db:
                db.execute("UPDATE code_sources SET last_error=?,last_checked=?,next_run=? WHERE id=?",
                           (str(error)[:1000], time.time(), time.time()+300, payload["source_id"]))
            raise

    def backup(self, context, payload, task_id):
        context.require("backup.manage")
        self.access.revalidate(context)
        backups = self.access.root / "runtime" / "backups"
        backups.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=backups) as staging:
            destination = Path(staging) / "snapshot"
            destination.mkdir(mode=0o700)
            with self.access.connect() as source, sqlite3.connect(destination / "control.sqlite") as target:
                source.backup(target)
            (destination / "control.sqlite").chmod(0o600)
            copied = []
            for folder in (self.access.root / "library").glob("*"):
                if not (folder / "catalog.sqlite").is_file() or self.access.space_level(context, folder.name) != "manage":
                    continue
                target = destination / "library" / folder.name
                target.mkdir(parents=True)
                with library(self.access.root, folder.name) as catalog, sqlite3.connect(target / "catalog.sqlite") as db:
                    version = catalog.db.execute("PRAGMA data_version").fetchone()[0]
                    before = backup_signature(folder)
                    catalog.db.backup(db)
                    for name in ("raw", "work", "extractions", "releases"):
                        source = folder / name
                        if source.exists():
                            shutil.copytree(source, target / name)
                    if version != catalog.db.execute("PRAGMA data_version").fetchone()[0] or before != backup_signature(folder):
                        raise DependencyUnavailable("unavailable", "Source changed during backup; retry")
                copied.append(folder.name)
            hashes = {str(p.relative_to(destination)): file_digest(p) for p in destination.rglob("*") if p.is_file()}
            (destination / "manifest.json").write_text(json.dumps({"spaces": copied, "files": hashes}, indent=2))
            self.access.revalidate(context)
            destination.rename(backups / task_id)
        return {"backup_id": task_id, "spaces": copied, "files": len(hashes), "status": "complete"}


def backup_signature(folder):
    """Reject a changing working draft instead of presenting a torn filesystem copy as a backup."""
    result = {}
    for name in ("raw", "work", "extractions", "releases"):
        source = folder / name
        if source.is_symlink():
            raise ValueError("Backup source contains a symbolic link")
        for path in source.rglob("*"):
            if path.is_symlink():
                raise ValueError("Backup source contains a symbolic link")
            if path.is_file():
                stat = path.stat()
                result[str(path.relative_to(folder))] = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return result
