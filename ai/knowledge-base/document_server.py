"""Local management API for saved originals, algorithm jobs, ICM drafts and evidence search."""

import argparse
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "scripts"))
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from kb_core import ROOT, identifier, load, now
from kb_document_icm import check_draft
from kb_document_search import publish_demo, search_documents, warm_search
from kb_document_runtime import DOCUMENT_CACHE
from kb_documents import library
from kb_parsers import DEFAULT_OPTIONS
from kb_access import AccessStore
from kb_http_access import install_access, preflight_upload, validate_draft_access
from kb_tasks import DOCUMENT_JOBS_SCHEMA, TaskQueue

JOBS = DOCUMENT_JOBS_SCHEMA


def create_app(root=ROOT):
    """All endpoints resolve IDs inside one local space, using the same CLI services."""
    access = AccessStore(root)
    tasks = TaskQueue(access)

    @asynccontextmanager
    async def lifespan(app):
        if root == ROOT:
            # Imported ASGI apps must obey the same initialization as mcp_server.py.
            from kb_config import initialize
            from xin_config import current
            initialize()
        # Queued work is durable and explicitly retryable after a process interruption.
        for path in (root / "library").glob("*/catalog.sqlite"):
            with library(root, path.parent.name) as store, store.db:
                store.db.execute(JOBS)
                # Legacy jobs have no resumable task. New persisted jobs are recovered by leases.
                with access.connect() as control:
                    registered = {r[0] for r in control.execute("SELECT id FROM tasks")}
                for row in store.db.execute("SELECT id FROM jobs WHERE status IN ('queued','running')").fetchall():
                    if row["id"] not in registered:
                        store.db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (row["id"],))
            # Latest releases are ready before the API accepts queries; legacy statistics migrate once.
            with library(root, path.parent.name) as store:
                try:
                    warm_search(store)
                except Exception:
                    # A broken space must still allow document management; its queries fail closed.
                    logging.getLogger(__name__).warning('Search warmup failed for %s', path.parent.name, exc_info=True)
        # The official MCP session manager owns its own transport task group.
        tasks.start()
        try:
            async with app.state.mcp_manager.run():
                yield
        finally:
            tasks.stop()
            DOCUMENT_CACHE.clear(root)

    app = FastAPI(lifespan=lifespan)
    app.state.tasks = tasks
    install_access(app, access)
    from kb_mcp_transport import install_mcp
    install_mcp(app, access)

    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    @app.exception_handler(sqlite3.Error)
    async def invalid(request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    class Classification(BaseModel):
        # Null is accepted for older forms; storage resolves it to the saved or default label.
        category: str | None = None
        title: str | None = None
        kind: str | None = None
        tags: list[str] | None = None
        source_url: str | None = None

        @field_validator("source_url")
        @classmethod
        def safe_source_url(cls, value):
            if value:
                from urllib.parse import urlsplit
                parsed = urlsplit(value)
                if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                        or parsed.password or any(ord(c) < 32 for c in value)):
                    raise ValueError("Source URL must be an HTTP(S) address without embedded credentials")
            return value

    class Content(BaseModel):
        content: str

    class Query(BaseModel):
        question: str = Field(min_length=1, max_length=2000)
        category: str | None = None

    @app.get("/kb-api/spaces")
    def spaces(request: Request):
        return sorted(path.parent.name for path in (root / "library").glob("*/catalog.sqlite")
                      if access.space_level(request.state.auth, path.parent.name))

    @app.post("/kb-api/spaces/{space}")
    def create_space(space: str, request: Request):
        # Existing spaces cannot be claimed by guessing their name.
        if (root / "library" / space / "catalog.sqlite").exists():
            access.require_space(request.state.auth, space, manage=True)
        with library(root, space, create=True) as store:
            access.grant_space(request.state.auth.principal_id, space, "manage")
            return {"space": space}

    @app.get("/kb-api/{space}/categories")
    def categories(space: str, request: Request):
        with library(root, space) as store:
            ids = access.visible_documents(request.state.auth, space,
                [row[0] for row in store.db.execute("SELECT id FROM documents")])
            if access.space_level(request.state.auth, space) == "manage":
                return store.categories()
            names = {row["category"] for row in store.versions() if row["document_id"] in ids}
            return [row for row in store.categories() if row["name"] in names]

    @app.post("/kb-api/{space}/categories")
    def add_category(space: str, data: Content, request: Request):
        with library(root, space) as store:
            created = store.categories(data.content)
            if access.space_level(request.state.auth, space) == "manage":
                return created
            # POST must not reveal labels hidden by the corresponding scoped GET.
            visible = categories(space, request)
            names = {r["name"] for r in visible} | {data.content.strip()}
            return [r for r in created if r["name"] in names]

    @app.get("/kb-api/{space}/documents")
    def documents(space: str, request: Request):
        with library(root, space) as store:
            rows = store.versions()
            allowed = access.visible_documents(request.state.auth, space, {r["document_id"] for r in rows})
            with access.connect() as db:
                visibility = {r["document"]: r["visibility"] for r in db.execute(
                    "SELECT document,visibility FROM document_access WHERE space=?", (space,))}
            return [{**{k: v for k, v in r.items() if k not in {"raw_path", "format_json"}},
                     "can_edit": can_edit(r["document_id"], request.state.auth, space),
                     "visibility": visibility.get(r["document_id"], "private")}
                    for r in rows if r["document_id"] in allowed]

    @app.post("/kb-api/{space}/upload")
    def upload(space: str, request: Request, file: UploadFile = File(...), document_id: str | None = Form(None),
               category: str | None = Form(None)):
        with library(root, space) as store:
            preflight_upload(access, request.state.auth, store, file.file, document_id)
            result = store.upload(file.filename, file.file, document_id=document_id, category=category)
            with access.connect() as db:
                registered = db.execute("SELECT 1 FROM document_access WHERE space=? AND document=?",
                                        (space, result["document_id"])).fetchone()
            if not registered:
                access.register_document(request.state.auth, space, result["document_id"])
            return result

    @app.put("/kb-api/{space}/versions/{version}")
    def classify(space: str, version: str, data: Classification):
        with library(root, space) as store:
            return store.classify(version, **data.model_dump())

    @app.get("/kb-api/{space}/versions/{version}/raw")
    def original(space: str, version: str, inline: bool = False):
        with library(root, space) as store:
            item = store.version(version)
            # Only PDF is displayed inline; uploaded HTML remains a downloaded original.
            disposition = "inline" if inline and item["file_type"] == "pdf" else "attachment"
            return FileResponse(item["raw_path"], filename=item["filename"],
                                media_type=item["mime_type"], content_disposition_type=disposition)

    @app.post("/kb-api/{space}/versions/{version}/prepare")
    def process(space: str, version: str, options: dict, request: Request):
        if set(options) - DEFAULT_OPTIONS.keys():
            raise ValueError("未知解析选项")
        with library(root, space) as store:
            item = store.version(version)
            if item["category_id"] is None:
                raise ValueError("请先选择并保存主分类，再生成算法草稿")
        job = tasks.enqueue(request.state.auth, "document.prepare", {"space": space, "version": version, "options": options})
        with library(root, space) as store, store.db:
            store.db.execute(JOBS)
            store.db.execute("INSERT OR IGNORE INTO jobs VALUES (?,?,'queued',?,NULL,NULL)", (job, version, now()))
        return {"id": job}

    @app.get("/kb-api/{space}/jobs")
    def jobs(space: str, request: Request):
        with library(root, space) as store, store.db:
            store.db.execute(JOBS)
            rows = store.db.execute("""SELECT j.*,v.document_id FROM jobs j JOIN versions v
                ON j.version_id=v.id ORDER BY j.rowid DESC""").fetchall()
            allowed = access.visible_documents(request.state.auth, space, {r["document_id"] for r in rows})
            return [dict(r) for r in rows if r["document_id"] in allowed
                    and (access.space_level(request.state.auth, space) == "manage"
                         or can_edit(r["document_id"], request.state.auth, space))][:40]

    def can_edit(document, context, space):
        from kb_access import AccessDenied
        try:
            access.require_document(context, space, document, write=True)
            return True
        except AccessDenied:
            return False

    @app.get("/kb-api/{space}/versions/{version}/runs")
    def runs(space: str, version: str):
        with library(root, space) as store:
            store.version(version)
            return [dict(row) for row in store.db.execute(
                "SELECT * FROM runs WHERE version_id=? ORDER BY rowid DESC", (version,))]

    def run_path(store, run):
        run = identifier(run)
        if not store.db.execute("SELECT 1 FROM runs WHERE id=?", (run,)).fetchone():
            raise ValueError("Unknown draft")
        return store.directory / "work" / run

    @app.get("/kb-api/{space}/runs/{run}")
    def draft(space: str, run: str):
        with library(root, space) as store:
            folder = run_path(store, run)
            return {
                "blocks": load(folder / "blocks.json") if (folder / "blocks.json").exists() else {},
                "spans": load(folder / "spans.json") if (folder / "spans.json").exists() else {},
                "notes": [{"id": p.stem, "content": p.read_text(encoding="utf-8")}
                          for p in sorted((folder / "concepts").glob("*.md")) if not p.is_symlink()],
                "check": (folder / "check.md").read_text() if (folder / "check.md").exists() else "",
                "extraction": load(folder / "extraction.json") if (folder / "extraction.json").exists() else {},
            }

    @app.put("/kb-api/{space}/runs/{run}/notes/{note}")
    def save_note(space: str, run: str, note: str, data: Content):
        with library(root, space) as store, store.db:
            store.db.execute("BEGIN IMMEDIATE")
            folder = run_path(store, run)
            row = store.db.execute("SELECT status,version_id FROM runs WHERE id=?", (run,)).fetchone()
            if row["status"] != "draft" or store.version(row["version_id"])["draft_run"] != run:
                raise ValueError("请选择当前草稿进行编辑")
            path = folder / "concepts" / (identifier(note) + ".md")
            if path.is_symlink():
                raise ValueError("Invalid draft file")
            path.write_text(data.content, encoding="utf-8")
            (folder / "check.md").unlink(missing_ok=True)
        return {"saved": True}

    @app.post("/kb-api/{space}/runs/{run}/select")
    def select(space: str, run: str):
        with library(root, space) as store, store.db:
            run_path(store, run)
            row = store.db.execute("SELECT version_id,status FROM runs WHERE id=?", (run,)).fetchone()
            if row["status"] != "draft":
                raise ValueError("请选择待检查的草稿")
            store.db.execute("UPDATE versions SET draft_run=? WHERE id=?", (run, row["version_id"]))
            return {"selected": run}

    @app.post("/kb-api/{space}/runs/{run}/check")
    def check(space: str, run: str, request: Request):
        with library(root, space) as store:
            validate_draft_access(access, request.state.auth, store, run)
            return check_draft(store, run)

    @app.post("/kb-api/{space}/runs/{run}/publish")
    def publish(space: str, run: str, request: Request):
        with library(root, space) as store:
            validate_draft_access(access, request.state.auth, store, run)
            result = publish_demo(store, run)
            # Finish cache preparation before reporting success to the interactive publisher.
            warm_search(store, result['release_id'])
            return result

    @app.post("/kb-api/{space}/search")
    def search(space: str, data: Query, request: Request):
        return app.state.tools.search(request.state.auth, space, data.question, category=data.category)

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8011)
    uvicorn.run(app, host="127.0.0.1", port=parser.parse_args().port)
