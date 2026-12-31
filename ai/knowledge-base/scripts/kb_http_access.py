"""Authorization at the existing document API boundary, including downloads and drafts."""

import hashlib
import os
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from kb_access import AccessDenied, AuthContext, ROLE_CAPABILITIES
from kb_business_queries import DependencyUnavailable, self_query
from kb_documents import library


def member_secret():
    from kb_config import setting
    return setting("auth.jwt-secret")


def bearer(request):
    value = request.headers.get("authorization", "")
    if not value.startswith("Bearer "):
        raise AccessDenied("Authentication required", status=401)
    return value[7:]


class BodyLimitMiddleware:
    """Bound JSON before protocol parsing and multipart bytes before temporary-file growth."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        multipart = headers.get(b"content-type", b"").startswith(b"multipart/form-data")
        limit = 65 * 1024 * 1024 if multipart else 1024 * 1024
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            return await JSONResponse({"detail": "Invalid request size"}, status_code=400)(scope, receive, send)
        if declared > limit:
            return await JSONResponse({"detail": "Request is too large"}, status_code=413)(scope, receive, send)
        size = 0
        if multipart:
            async def bounded_receive():
                nonlocal size
                event = await receive()
                size += len(event.get("body", b""))
                if size > limit:
                    raise HTTPException(status_code=413, detail="Request is too large")
                return event
            return await self.app(scope, bounded_receive, send)
        chunks = []
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            size += len(event.get("body", b""))
            if size > limit:
                return await JSONResponse({"detail": "Request is too large"}, status_code=413)(scope, receive, send)
            chunks.append(event.get("body", b""))
            if not event.get("more_body"):
                break
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()
        await self.app(scope, replay, send)


def install_access(app, access):
    """There is no anonymous compatibility mode when the server is exposed to multiple users."""
    app.state.access = access
    app.add_middleware(BodyLimitMiddleware)

    @app.exception_handler(AccessDenied)
    async def denied(request, error):
        return JSONResponse({"detail": str(error)}, status_code=error.status,
                            headers={"WWW-Authenticate": "Bearer"} if error.status == 401 else {})

    @app.exception_handler(DependencyUnavailable)
    async def unavailable(request, error):
        return JSONResponse({"status": error.status, "detail": str(error)}, status_code=503)

    @app.middleware("http")
    async def authorize(request, call_next):
        path = request.url.path
        if not (path.startswith("/kb-api") or path.startswith("/mcp")
                or path in {"/docs", "/redoc", "/openapi.json"}):
            return await call_next(request)
        context = None
        try:
            if path == "/kb-api/auth/exchange" and request.method == "POST":
                return await call_next(request)
            # 仅在同步的认证与配额扣减间复用连接；跨越 await 前必须释放线程局部句柄。
            with access.request_connection():
                context = access.authenticate(bearer(request))
                access.enforce_quota(context)
            request.state.auth = context
            if path.startswith("/mcp"):
                # The MCP transport independently authenticates each tool/list call as well.
                return await call_next(request)
            if path in {"/docs", "/redoc", "/openapi.json"} or path.startswith("/kb-api/admin/"):
                context.require("access.manage")
            elif path.startswith("/kb-api/spaces"):
                if request.method != "GET":
                    context.require("spaces.create")
            elif path.startswith("/kb-api/auth") or path == "/kb-api/tools":
                pass
            else:
                parts = path.removeprefix("/kb-api/").split("/")
                space = parts[0]
                access.require_space(context, space, write=request.method != "GET" and parts[1:] != ["search"])
                if len(parts) > 2 and parts[1] in {"versions", "runs", "documents"}:
                    with library(access.root, space) as catalog:
                        if parts[1] == "versions":
                            row = catalog.db.execute("SELECT document_id FROM versions WHERE id=?", (parts[2],)).fetchone()
                        elif parts[1] == "runs":
                            row = catalog.db.execute("""SELECT v.document_id FROM runs r JOIN versions v
                                ON v.id=r.version_id WHERE r.id=?""", (parts[2],)).fetchone()
                        else:
                            row = catalog.db.execute("SELECT id AS document_id FROM documents WHERE id=?", (parts[2],)).fetchone()
                        if not row:
                            raise AccessDenied()
                        # Work-in-progress concepts can contain private relation suggestions.
                        write = request.method != "GET" or parts[1] == "runs" or parts[-1] == "runs"
                        access.require_document(context, space, row["document_id"], write=write)
                if request.method != "GET" and parts[1:] != ["search"]:
                    context.require("documents.upload")
                if parts[-1:] == ["publish"]:
                    context.require("release.publish")
                    access.require_space(context, space, manage=True)
            access.audit(context, request.method + " " + path)
            return await call_next(request)
        except AccessDenied as error:
            access.audit(context, "http.denied", verdict="denied", reason=str(error))
            return await denied(request, error)

    @app.get("/kb-api/auth/me")
    def me(request: Request):
        context = request.state.auth
        with access.connect() as db:
            grants = {r["space"]: r["access"] for r in db.execute(
                "SELECT space,access FROM space_grants WHERE principal=?", (context.principal_id,))}
        return {"principal_id": context.principal_id, "member_bound": context.member_id is not None,
                "capabilities": sorted(context.capabilities), "space_grants": grants}

    class CredentialInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        label: str = Field(min_length=1, max_length=100)
        lifetime: int = Field(default=86400 * 30, ge=60, le=86400 * 90)

    @app.post("/kb-api/auth/exchange")
    def exchange(request: Request):
        # Reuse the established member login token solely to obtain a purpose-specific MCP token.
        # Signature/expiry validation stays in an established library; no unverified payload is trusted.
        import jwt
        secret = member_secret()
        if not secret:
            raise DependencyUnavailable(reason="Member login exchange is not configured")
        try:
            payload = jwt.decode(bearer(request), secret, algorithms=["HS256"],
                                 options={"require": ["exp", "nbf", "iat", "id"]})
            member_id = str(payload["id"])
            if not member_id.isdigit() or len(member_id) > 20:
                raise ValueError("Invalid member")
        except (jwt.PyJWTError, ValueError):
            raise AccessDenied("Member authentication required", status=401) from None
        with access.connect() as db:
            row = db.execute("SELECT id FROM principals WHERE member_id=?", (member_id,)).fetchone()
        if row:
            principal = row["id"]
        else:
            principal = "member:" + member_id
            try:
                access.create_principal(principal, member_id=member_id)
            except sqlite3.IntegrityError:
                # Concurrent first logins resolve to the same authoritative account binding.
                with access.connect() as db:
                    row = db.execute("SELECT id FROM principals WHERE member_id=?", (member_id,)).fetchone()
                if not row:
                    raise AccessDenied()
                principal = row["id"]
        access.enforce_quota(AuthContext(principal, "member-exchange", member_id, frozenset(), 0))
        access.audit(None, "member.exchange", object_id=principal)
        return access.issue(principal, label="Member login exchange")

    @app.get("/kb-api/auth/credentials")
    def credentials(request: Request):
        return access.credentials(request.state.auth)

    @app.post("/kb-api/auth/credentials")
    def issue(request: Request, data: CredentialInput):
        access.audit(request.state.auth, "credential.issue")
        return access.issue(request.state.auth.principal_id, label=data.label, lifetime=data.lifetime)

    @app.delete("/kb-api/auth/credentials/{credential_id}")
    def revoke(credential_id: str, request: Request):
        access.revoke(request.state.auth, credential_id)
        return {"revoked": True}

    class PrincipalInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        id: str = Field(min_length=1, max_length=100)
        name: str | None = None
        member_id: str | None = None
        roles: list[str] = Field(default_factory=lambda: ["member"])

    @app.post("/kb-api/admin/principals")
    def add_principal(data: PrincipalInput, request: Request):
        access.create_principal(data.id, name=data.name, member_id=data.member_id, roles=data.roles)
        access.audit(request.state.auth, "principal.create", object_id=data.id)
        return {"id": data.id}

    @app.get("/kb-api/admin/principals")
    def principals():
        with access.connect() as db:
            import json
            return [{**dict(row), "roles": json.loads(row["roles"])} for row in db.execute(
                "SELECT id,name,member_id,roles,enabled,revision FROM principals ORDER BY id")]

    class PrincipalState(BaseModel):
        model_config = ConfigDict(extra="forbid")
        enabled: bool

    @app.put("/kb-api/admin/principals/{principal}/state")
    def principal_state(principal: str, data: PrincipalState, request: Request):
        if principal == request.state.auth.principal_id and not data.enabled:
            raise ValueError("Use another maintenance identity to disable this account")
        with access.connect() as db:
            changed = db.execute("UPDATE principals SET enabled=?,revision=revision+1 WHERE id=?",
                                 (int(data.enabled), principal)).rowcount
        if not changed:
            raise AccessDenied()
        access.audit(request.state.auth, "principal.state", object_id=principal)
        return {"saved": True}

    class RoleInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        roles: list[str]

    @app.put("/kb-api/admin/principals/{principal}/roles")
    def principal_roles(principal: str, data: RoleInput, request: Request):
        import json
        if not data.roles or set(data.roles) - ROLE_CAPABILITIES.keys():
            raise ValueError("Invalid roles")
        if principal == request.state.auth.principal_id and "kb_admin" not in data.roles:
            raise ValueError("Use another maintenance identity to remove your management role")
        with access.connect() as db:
            changed = db.execute("UPDATE principals SET roles=?,revision=revision+1 WHERE id=?",
                                 (json.dumps(sorted(set(data.roles))), principal)).rowcount
        if not changed:
            raise AccessDenied()
        access.audit(request.state.auth, "principal.roles", object_id=principal)
        return {"saved": True}

    @app.post("/kb-api/admin/principals/{principal}/credentials")
    def principal_credential(principal: str, data: CredentialInput, request: Request):
        access.audit(request.state.auth, "credential.issue_for_principal", object_id=principal)
        return access.issue(principal, label=data.label, lifetime=data.lifetime)

    class GrantInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        principal_id: str
        space: str
        access: str

    @app.put("/kb-api/admin/grants")
    def grant(data: GrantInput, request: Request):
        with library(access.root, data.space):
            access.grant_space(data.principal_id, data.space, data.access)
        access.audit(request.state.auth, "space.grant", space=data.space, object_id=data.principal_id)
        return {"saved": True}

    @app.delete("/kb-api/admin/grants/{principal}/{space}")
    def remove_grant(principal: str, space: str, request: Request):
        with access.connect() as db:
            db.execute("DELETE FROM space_grants WHERE principal=? AND space=?", (principal, space))
            db.execute("UPDATE principals SET revision=revision+1 WHERE id=?", (principal,))
        access.audit(request.state.auth, "space.revoke", space=space, object_id=principal)
        return {"revoked": True}

    class VisibilityInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        visibility: str

    @app.put("/kb-api/{space}/documents/{document}/visibility")
    def visibility(space: str, document: str, data: VisibilityInput, request: Request):
        access.set_visibility(request.state.auth, space, document, data.visibility)
        return {"visibility": data.visibility}

    class BusinessQuery(BaseModel):
        model_config = ConfigDict(extra="forbid")
        query_id: str
        params: dict = Field(default_factory=dict)

    # This route is outside a document space, so it has a separate explicit policy check.
    @app.post("/kb-api/auth/self-query")
    def business_query(data: BusinessQuery, request: Request):
        return self_query(access.root, access, request.state.auth, data.query_id, data.params)

    @app.get("/kb-api/auth/tasks")
    def tasks(request: Request):
        return app.state.tasks.list(request.state.auth)

    @app.post("/kb-api/auth/tasks/backup")
    def backup(request: Request):
        identifier = app.state.tasks.enqueue(request.state.auth, "backup.create", {})
        return {"id": identifier}

    @app.post("/kb-api/auth/tasks/{identifier}/retry")
    def retry_task(identifier: str, request: Request):
        return {"id": app.state.tasks.retry(request.state.auth, identifier)}

    @app.delete("/kb-api/auth/tasks/{identifier}")
    def cancel_task(identifier: str, request: Request):
        app.state.tasks.cancel(request.state.auth, identifier)
        return {"cancelled": True}

    from kb_sources import SourceService
    sources = SourceService(access)

    @app.get("/kb-api/admin/source-configs")
    def source_configs():
        return [{"id": c["id"], "project": c["project"], "kind": c["kind"]}
                for c in sources.configurations().values()]

    class SourceInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        config_ref: str

    @app.post("/kb-api/admin/sources")
    def register_source(data: SourceInput, request: Request):
        return sources.register(request.state.auth, data.config_ref)

    @app.get("/kb-api/auth/sources")
    def visible_sources(request: Request):
        if not request.state.auth.capabilities & {"code.read", "sources.manage", "sources.refresh"}:
            raise AccessDenied()
        return sources.list(request.state.auth)

    class SourceState(BaseModel):
        model_config = ConfigDict(extra="forbid")
        enabled: bool
        interval_seconds: int = Field(ge=60, le=604800)

    @app.put("/kb-api/admin/sources/{source_id}")
    def source_state(source_id: str, data: SourceState, request: Request):
        import time
        request.state.auth.require("sources.manage")
        sources.source(request.state.auth, source_id, refresh=True)
        from xin_config import current
        if current("knowledge") is not None:
            raise ValueError("Source schedules are managed in Nacos KNOWLEDGE/runtime.yaml; restart to apply")
        with access.connect() as db:
            db.execute("UPDATE code_sources SET enabled=?,interval_seconds=?,next_run=? WHERE id=?",
                       (int(data.enabled), data.interval_seconds, time.time()+data.interval_seconds, source_id))
        access.audit(request.state.auth, "source.schedule", object_id=source_id)
        return {"saved": True}

    class ProjectGrant(BaseModel):
        model_config = ConfigDict(extra="forbid")
        principal_id: str
        project: str
        access: str

    @app.put("/kb-api/admin/project-grants")
    def project_grant(data: ProjectGrant, request: Request):
        access.grant_project(data.principal_id, data.project, data.access)
        access.audit(request.state.auth, "project.grant", object_id=data.project)
        return {"saved": True}

    @app.delete("/kb-api/admin/project-grants/{principal}/{project}")
    def remove_project_grant(principal: str, project: str, request: Request):
        with access.connect() as db:
            db.execute("DELETE FROM project_grants WHERE principal=? AND project=?", (principal, project))
            db.execute("UPDATE principals SET revision=revision+1 WHERE id=?", (principal,))
        access.audit(request.state.auth, "project.revoke", object_id=project)
        return {"revoked": True}

    class RefreshInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        source_id: str

    @app.post("/kb-api/auth/tasks/source-refresh")
    def source_refresh(data: RefreshInput, request: Request):
        return {"id": app.state.tasks.enqueue(request.state.auth, "source.refresh", data.model_dump())}

    @app.post("/kb-api/auth/tasks/refresh-due")
    def refresh_due(request: Request):
        import time
        context = request.state.auth
        if not context.capabilities & {"sources.manage", "sources.refresh"}:
            raise AccessDenied()
        result = []
        for item in sources.list(context):
            if item["enabled"] and item["next_run"] <= time.time():
                result.append(app.state.tasks.enqueue(context, "source.refresh", {"source_id": item["id"]}))
        return {"tasks": result}


def preflight_upload(access, context, catalog, stream, document_id):
    """Catalog-wide digest deduplication must not reveal another user's private document."""
    if document_id:
        access.require_document(context, catalog.directory.name, document_id, write=True)
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(1024 * 1024):
        size += len(block)
        if size > 64 * 1024 * 1024:
            raise ValueError("Upload exceeds the 64 MiB limit")
        digest.update(block)
    stream.seek(0)
    row = catalog.db.execute("SELECT document_id FROM versions WHERE digest=?", (digest.hexdigest(),)).fetchone()
    if row:
        access.require_document(context, catalog.directory.name, row["document_id"], write=True)


def validate_draft_access(access, context, catalog, run):
    """Checking a guessed hidden cross-document target must not act as an existence oracle."""
    from check_knowledge import read_note
    from kb_core import identifier
    folder = catalog.directory / "work" / identifier(run) / "concepts"
    for path in folder.glob("*.md"):
        metadata, _ = read_note(path)
        for target in metadata.get("external_related", []):
            row = catalog.db.execute("SELECT document_id FROM versions WHERE id=?", (target.get("version_id"),)).fetchone()
            if not row:
                raise AccessDenied()
            access.require_document(context, catalog.directory.name, row["document_id"])
