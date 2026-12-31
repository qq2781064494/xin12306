"""Personal MCP credentials and object scopes shared by HTTP, tools and workers."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import local
from uuid import uuid4

ROLE_CAPABILITIES = {
    "member": {"knowledge.read", "documents.upload", "database.self", "notes.write"},
    "developer": {"knowledge.read", "documents.upload", "database.self", "code.read", "notes.write"},
    "operator": {"knowledge.read", "operations.read", "notes.write"},
    "kb_admin": {"knowledge.read", "documents.upload", "documents.manage", "spaces.create",
                 "release.publish", "access.manage", "audit.read", "jobs.manage", "backup.manage", "sources.manage"},
    "scheduler": {"sources.refresh"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS principals (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, member_id TEXT, roles TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS credentials (
 id TEXT PRIMARY KEY, principal TEXT NOT NULL REFERENCES principals(id), digest TEXT NOT NULL UNIQUE,
 label TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS unique_member_identity ON principals(member_id) WHERE member_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS space_grants (
 principal TEXT NOT NULL REFERENCES principals(id), space TEXT NOT NULL, access TEXT NOT NULL,
 PRIMARY KEY(principal,space));
CREATE TABLE IF NOT EXISTS document_access (
 space TEXT NOT NULL, document TEXT NOT NULL, owner TEXT NOT NULL REFERENCES principals(id),
 visibility TEXT NOT NULL DEFAULT 'private', PRIMARY KEY(space,document));
CREATE TABLE IF NOT EXISTS audit_events (
 id TEXT PRIMARY KEY, created REAL NOT NULL, principal TEXT, credential TEXT,
 action TEXT NOT NULL, space TEXT, object_id TEXT, verdict TEXT NOT NULL, reason TEXT);
CREATE INDEX IF NOT EXISTS audit_actor ON audit_events(principal,created);
CREATE TABLE IF NOT EXISTS request_quotas (
 principal TEXT NOT NULL, period INTEGER NOT NULL, bucket INTEGER NOT NULL, requests INTEGER NOT NULL,
 PRIMARY KEY(principal,period,bucket));
CREATE TABLE IF NOT EXISTS project_grants (
 principal TEXT NOT NULL REFERENCES principals(id), project TEXT NOT NULL, access TEXT NOT NULL,
 PRIMARY KEY(principal,project));
"""


class AccessDenied(Exception):
    """Do not attach hidden resource names to this public exception."""

    def __init__(self, message="Access denied", *, status=403):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class AuthContext:
    principal_id: str
    credential_id: str
    member_id: str | None
    capabilities: frozenset[str]
    revision: int

    def require(self, capability):
        if capability not in self.capabilities:
            raise AccessDenied()


class AccessStore:
    def __init__(self, root):
        self.root = Path(root)
        self._request = local()
        self.path = self.root / "runtime" / "control.sqlite"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        # Credentials and policy belong to this machine, never a published knowledge package.
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        idle = getattr(self._request, "idle", None)
        if idle is not None:
            db, identity = idle
            if not os.path.samestat(identity, self.path.stat()):
                raise AccessDenied("Authorization changed; reconnect", status=401)
            # 嵌套调用仍独立开库，避免内层退出时提交外层事务。
            self._request.idle = None
            try:
                with db:
                    yield db
            finally:
                self._request.idle = idle
            return
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def request_connection(self):
        """同步工具调用仅复用句柄，不能跨调用保存事务、凭据或授权结论。"""
        identity = self.path.stat()
        with self.connect() as db:
            self._request.idle = db, identity
            try:
                yield
            finally:
                del self._request.idle

    def create_principal(self, principal_id, *, name=None, member_id=None, roles=("member",)):
        if (not principal_id or len(principal_id) > 100 or not roles
                or set(roles) - ROLE_CAPABILITIES.keys()):
            raise ValueError("Invalid principal or role")
        if member_id is not None and (not str(member_id).isdigit() or len(str(member_id)) > 20):
            raise ValueError("Invalid member identity")
        with self.connect() as db:
            db.execute("INSERT INTO principals(id,name,member_id,roles) VALUES (?,?,?,?)",
                       (principal_id, name or principal_id, str(member_id) if member_id is not None else None,
                        json.dumps(sorted(set(roles)))))
        return principal_id

    def issue(self, principal_id, *, label="MCP", lifetime=86400 * 30):
        if not 60 <= lifetime <= 86400 * 90 or not label or len(label) > 100:
            raise ValueError("Invalid credential lifetime or label")
        credential_id = uuid4().hex
        token = "kb_" + credential_id + "." + secrets.token_urlsafe(32)
        with self.connect() as db:
            row = db.execute("SELECT enabled FROM principals WHERE id=?", (principal_id,)).fetchone()
            if not row or not row["enabled"]:
                raise AccessDenied()
            db.execute("INSERT INTO credentials VALUES (?,?,?,?,?,?,0)",
                       (credential_id, principal_id, hashlib.sha256(token.encode()).hexdigest(),
                        label, time.time(), time.time() + lifetime))
        return {"id": credential_id, "token": token, "expires_in": lifetime}

    def authenticate(self, token):
        if not isinstance(token, str) or not token.startswith("kb_") or len(token) > 300:
            raise AccessDenied("Authentication required", status=401)
        with self.connect() as db:
            row = db.execute("""SELECT p.*,c.id AS credential_id,c.expires,c.revoked
                FROM credentials c JOIN principals p ON p.id=c.principal WHERE c.digest=?""",
                (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not row or row["revoked"] or not row["enabled"] or row["expires"] <= time.time():
            raise AccessDenied("Authentication required", status=401)
        capabilities = frozenset().union(*(ROLE_CAPABILITIES[r] for r in json.loads(row["roles"])))
        return AuthContext(row["id"], row["credential_id"], row["member_id"], capabilities, row["revision"])

    def revalidate(self, context, *, space=None):
        # 同一次读取核验凭证、身份版本和可选空间权限；不能复用上次请求的授权。
        with self.connect() as db:
            row = db.execute("""SELECT p.enabled,p.revision,c.revoked,c.expires,g.access
                FROM credentials c JOIN principals p ON p.id=c.principal
                LEFT JOIN space_grants g ON g.principal=p.id AND g.space=?
                WHERE c.id=? AND p.id=?""", (space, context.credential_id, context.principal_id)).fetchone()
        if (not row or not row["enabled"] or row["revoked"] or row["expires"] <= time.time()
                or row["revision"] != context.revision):
            raise AccessDenied("Authorization changed; reconnect", status=401)
        return row["access"]

    def context_for_credential(self, credential_id):
        """Internal worker lookup by stored credential ID; it is not an authentication endpoint."""
        with self.connect() as db:
            row = db.execute("""SELECT p.*,c.id AS credential_id,c.expires,c.revoked FROM credentials c
                JOIN principals p ON p.id=c.principal WHERE c.id=?""", (credential_id,)).fetchone()
        if not row or not row["enabled"] or row["revoked"] or row["expires"] <= time.time():
            raise AccessDenied("Submitting credential is no longer valid", status=401)
        capabilities = frozenset().union(*(ROLE_CAPABILITIES[r] for r in json.loads(row["roles"])))
        return AuthContext(row["id"], row["credential_id"], row["member_id"], capabilities, row["revision"])

    def revoke(self, context, credential_id):
        with self.connect() as db:
            row = db.execute("SELECT principal FROM credentials WHERE id=?", (credential_id,)).fetchone()
            if not row or (row["principal"] != context.principal_id
                           and "access.manage" not in context.capabilities):
                raise AccessDenied()
            db.execute("UPDATE credentials SET revoked=1 WHERE id=?", (credential_id,))
        self.audit(context, "credential.revoke", object_id=credential_id)

    def credentials(self, context):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT id,label,created,expires,revoked
                FROM credentials WHERE principal=? ORDER BY created DESC""", (context.principal_id,))]

    def grant_space(self, principal_id, space, access="read"):
        if access not in {"read", "write", "manage"}:
            raise ValueError("Invalid grant")
        from kb_core import identifier
        identifier(space)
        with self.connect() as db:
            db.execute("""INSERT INTO space_grants VALUES (?,?,?) ON CONFLICT(principal,space)
                        DO UPDATE SET access=excluded.access""", (principal_id, space, access))
            db.execute("UPDATE principals SET revision=revision+1 WHERE id=?", (principal_id,))

    def space_level(self, context, space):
        with self.connect() as db:
            row = db.execute("SELECT access FROM space_grants WHERE principal=? AND space=?",
                             (context.principal_id, space)).fetchone()
        return row["access"] if row else None

    def require_space(self, context, space, *, write=False, manage=False):
        level = self.revalidate(context, space=space)
        if not level or (write and level not in {"write", "manage"}) or (manage and level != "manage"):
            raise AccessDenied()
        return level

    def register_document(self, context, space, document):
        self.require_space(context, space, write=True)
        with self.connect() as db:
            db.execute("INSERT INTO document_access VALUES (?,?,?,'private')",
                       (space, document, context.principal_id))

    def require_document(self, context, space, document, *, write=False):
        if self.require_space(context, space, write=write) == "manage":
            return
        with self.connect() as db:
            row = db.execute("SELECT owner,visibility FROM document_access WHERE space=? AND document=?",
                             (space, document)).fetchone()
        if not row or (row["owner"] != context.principal_id and (write or row["visibility"] != "space")):
            raise AccessDenied()

    def visible_documents(self, context, space, document_ids):
        if self.require_space(context, space) == "manage":
            return frozenset(document_ids)
        with self.connect() as db:
            rows = db.execute("SELECT document FROM document_access WHERE space=? AND (owner=? OR visibility='space')",
                              (space, context.principal_id))
            visible = {r[0] for r in rows}
        return frozenset(set(document_ids) & visible)

    def set_visibility(self, context, space, document, visibility):
        if visibility not in {"private", "space"}:
            raise ValueError("Invalid visibility")
        self.require_document(context, space, document, write=True)
        with self.connect() as db:
            db.execute("""INSERT INTO document_access VALUES (?,?,?,?) ON CONFLICT(space,document)
                        DO UPDATE SET visibility=excluded.visibility""",
                       (space, document, context.principal_id, visibility))
        self.audit(context, "document.visibility", space=space, object_id=document)

    def audit(self, context, action, *, space=None, object_id=None, verdict="allowed", reason=None):
        with self.connect() as db:
            db.execute("INSERT INTO audit_events VALUES (?,?,?,?,?,?,?,?,?)",
                       (uuid4().hex, time.time(), context.principal_id if context else None,
                        context.credential_id if context else None, action, space, object_id, verdict, reason))

    def enforce_quota(self, context):
        """Atomic actor quotas work across HTTP workers; IP is not a substitute for identity."""
        from kb_config import setting
        budgets = [(60, setting("kb.rate.minute", 300)), (86400, setting("kb.rate.day", 3000))]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = int(time.time())
            for period, limit in budgets:
                if limit < 1:
                    raise ValueError("Invalid configured request quota")
                bucket = current // period
                row = db.execute("SELECT requests FROM request_quotas WHERE principal=? AND period=? AND bucket=?",
                                 (context.principal_id, period, bucket)).fetchone()
                if row and row[0] >= limit:
                    raise AccessDenied("Request quota exceeded", status=429)
            for period, _ in budgets:
                db.execute("""INSERT INTO request_quotas VALUES (?,?,?,1)
                    ON CONFLICT(principal,period,bucket) DO UPDATE SET requests=requests+1""",
                           (context.principal_id, period, current // period))
            db.execute("DELETE FROM request_quotas WHERE bucket * period < ?", (current - 172800,))

    def grant_project(self, principal, project, level):
        from kb_core import identifier
        identifier(project)
        if level not in {"read", "refresh", "manage"}:
            raise ValueError("Invalid project grant")
        with self.connect() as db:
            db.execute("INSERT INTO project_grants VALUES (?,?,?) ON CONFLICT(principal,project) DO UPDATE SET access=excluded.access",
                       (principal, project, level))
            db.execute("UPDATE principals SET revision=revision+1 WHERE id=?", (principal,))

    def require_project(self, context, project, *, refresh=False):
        self.revalidate(context)
        with self.connect() as db:
            row = db.execute("SELECT access FROM project_grants WHERE principal=? AND project=?", (context.principal_id, project)).fetchone()
        allowed = {"refresh", "manage"} if refresh else {"read", "manage"}
        if not row or row[0] not in allowed:
            raise AccessDenied()


def bootstrap(root, *, principal_id="local-maintainer", member_id=None):
    """Explicit local maintenance command; never called by server startup or an HTTP request."""
    store = AccessStore(root)
    with store.connect() as db:
        if db.execute("SELECT 1 FROM principals LIMIT 1").fetchone():
            raise ValueError("Access is already initialized; use an existing maintenance credential")
    store.create_principal(principal_id, member_id=member_id, roles=("kb_admin",))
    for path in (Path(root) / "library").glob("*/catalog.sqlite"):
        store.grant_space(principal_id, path.parent.name, "manage")
    return store.issue(principal_id, label="Initial local maintenance", lifetime=86400 * 7)
