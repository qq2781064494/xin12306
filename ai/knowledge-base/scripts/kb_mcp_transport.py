"""Official MCP transport with request-local identity and a shared, authorized tool registry."""

import json
import time
from contextvars import ContextVar

import anyio
import jsonschema
from fastapi import Request
from mcp import types
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.routing import Route

from kb_access import AccessDenied
from kb_business_queries import DependencyUnavailable, self_query
from kb_document_search import materialize, search_documents
from kb_document_runtime import DOCUMENT_CACHE
from kb_documents import library

CURRENT_IDENTITY = ContextVar("kb_mcp_identity", default=None)


def schema(properties=None, required=()):
    return {"type": "object", "properties": properties or {}, "required": list(required),
            "additionalProperties": False}


TEXT = {"type": "string", "minLength": 1, "maxLength": 2000}
SPACE = {"type": "string", "minLength": 1, "maxLength": 100}


class ToolService:
    def __init__(self, access):
        self.access = access
        self.root = access.root
        query = schema({"question": TEXT, "space": SPACE, "category": SPACE}, ("question", "space"))
        self.registry = {
            "kb_identity": ("knowledge.read", "Check the current member binding for one authorized space.",
                            schema({"space": SPACE}, ("space",))),
            "kb_ask": ("knowledge.read", "Find original evidence with bounded multi-hop retrieval.", query),
            "semantic_search": ("knowledge.read", "Search authorized documents with lexical multi-hop retrieval.",
                                schema({"query": TEXT, "space": SPACE, "category": SPACE}, ("query", "space"))),
            "db_query": ("database.self", "Run a registered query for the authenticated member only.",
                         schema({"query_id": {"type": "string", "enum": ["my_passengers", "my_tickets", "my_orders"]},
                                 "params": schema({"limit": {"type": "integer", "minimum": 1, "maximum": 200},
                                                   "offset": {"type": "integer", "minimum": 0, "maximum": 10000},
                                                   "id": {"type": "string", "pattern": "^[0-9]{1,20}$"}})}, ("query_id",))),
            "health": (None, "Read service availability without exposing hidden project statistics.", schema()),
            "coverage": ("knowledge.read", "Inspect evidence coverage within an authorized space.", schema({"space": SPACE}, ("space",))),
            "kb_status": ("knowledge.read", "Read authorized document release status.", schema({"space": SPACE}, ("space",))),
            "kb_projects_list": ("knowledge.read", "List authorized document spaces in this project.", schema()),
        }
        source_query = schema({"source_id": SPACE, "query": TEXT, "release_id": SPACE}, ("source_id", "query"))
        for name in ("code_search", "query_class", "find_endpoints", "find_source_endpoints", "query_table"):
            self.registry[name] = ("code.read", "Read authorized static source facts: " + name, source_query)
        self.registry["code_read"] = ("code.read", "Read a bounded source slice from a pinned snapshot.", schema(
            {"source_id": SPACE, "path": TEXT, "release_id": SPACE,
             "line_start": {"type": "integer", "minimum": 1}, "line_end": {"type": "integer", "minimum": 1}},
            ("source_id", "path")))

    def visible_spaces(self, context):
        self.access.revalidate(context)
        return sorted(p.parent.name for p in (self.root / "library").glob("*/catalog.sqlite")
                      if self.access.space_level(context, p.parent.name))

    def tools(self, context):
        self.access.revalidate(context)
        return [types.Tool(name=name, description=description, inputSchema=definition,
                           annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False))
                for name, (capability, description, definition) in self.registry.items()
                if name != "kb_identity" or context.member_id is not None
                if capability is None or capability in context.capabilities]

    def visible(self, context, catalog):
        allowed = self.access.visible_documents(context, catalog.directory.name,
            {r[0] for r in catalog.db.execute("SELECT id FROM documents")})
        row = catalog.db.execute("SELECT * FROM releases ORDER BY seq DESC LIMIT 1").fetchone()
        if not row:
            return allowed
        records = DOCUMENT_CACHE.get(catalog, row, materialize).scope(None).records
        # A shared note cannot launder a private dependency's interpretation into public results.
        while True:
            blocked = {record["source"]["document_id"] for record in records.values()
                if record["source"]["document_id"] in allowed and any(
                    edge["target"] not in records or records[edge["target"]]["source"]["document_id"] not in allowed
                    for edge in record["references"])}
            if not blocked:
                return allowed
            allowed = allowed - blocked

    def search(self, context, space, question, *, category=None):
        context.require("knowledge.read")
        self.access.require_space(context, space)
        self.access.audit(context, "knowledge.search", space=space)
        with library(self.root, space) as catalog:
            allowed = self.visible(context, catalog)
            result = search_documents(catalog, question, category=category, document_ids=allowed)
            # Recheck object visibility before returning evidence from a long-running query.
            self.access.revalidate(context)
            if self.visible(context, catalog) != allowed:
                raise AccessDenied("Document authorization changed; retry the query")
            for citation in result["citations"]:
                self.access.require_document(context, space, citation["document_id"])
            return result

    def status(self, context, space):
        self.access.require_space(context, space)
        with library(self.root, space) as catalog:
            allowed = self.visible(context, catalog)
            row = catalog.db.execute("SELECT * FROM releases ORDER BY seq DESC LIMIT 1").fetchone()
            if not row:
                return {"space": space, "release_id": None, "documents": 0, "blocks": 0, "coverage": "unverified"}
            prepared = DOCUMENT_CACHE.get(catalog, row, materialize)
            records = prepared.scope(None).records
            visible = [r for r in records.values() if r["source"]["document_id"] in allowed]
            return {"space": space, "release_id": row["id"], "blocks": len(visible),
                    "documents": len({r["source"]["document_id"] for r in visible}), "coverage": "unverified"}

    def call(self, context, name, arguments):
        self.access.revalidate(context)
        spec = self.registry.get(name)
        if not spec or (spec[0] and spec[0] not in context.capabilities):
            raise AccessDenied()
        # Validate only after authorization, including when an SDK has a shared schema cache.
        jsonschema.validate(arguments, spec[2])
        if name == "kb_identity":
            # 会员号仅来自本次凭据的受信绑定。身份校验不能扩大文档权限，后续检索仍须独立验权。
            try:
                if context.member_id is None:
                    raise AccessDenied()
                self.access.require_space(context, arguments["space"])
            except AccessDenied:
                self.access.audit(context, "tool.kb_identity", space=arguments["space"], verdict="denied")
                raise
        self.access.audit(context, "tool." + name, space=arguments.get("space"))
        started = time.monotonic()
        if name == "kb_identity":
            data = {"member_id": context.member_id, "space": arguments["space"]}
        elif name in {"kb_ask", "semantic_search"}:
            data = self.search(context, arguments["space"], arguments.get("question", arguments.get("query")),
                               category=arguments.get("category"))
        elif name == "db_query":
            data = self_query(self.root, self.access, context, arguments["query_id"], arguments.get("params"))
        elif name == "health":
            data = {"service": "knowledge-mcp", "status": "ready", "agent": False, "generative_models": False}
        elif name == "kb_projects_list":
            from kb_sources import SourceService
            sources = SourceService(self.access).list(context) if context.capabilities & {"code.read", "sources.manage"} else []
            data = {"project": "xin12306", "spaces": self.visible_spaces(context), "code_sources": sources}
        elif spec[0] == "code.read":
            from kb_sources import SourceService
            data = SourceService(self.access).query(context, name, arguments)
        else:
            data = self.status(context, arguments["space"])
        self.access.revalidate(context)
        anchors = data.get("evidence_anchors", [r["evidence_id"] for r in data.get("citations", [])])
        absent = ((name in {"kb_ask", "semantic_search"} and not data.get("citations"))
                  or (spec[0] == "code.read" and not anchors))
        envelope = {"status": "ok", "data": data,
                "grounding": {"coverage": "unverified", "evidence_anchors": anchors,
                    "not_in_kb": ["matching_indexed_evidence_in_searched_scope"] if absent else [],
                    "searched_scope": {key: arguments[key] for key in ("space", "source_id", "release_id") if key in arguments}},
                "execution": {"elapsed_ms": round((time.monotonic()-started)*1000, 3), "degraded": False}}
        if len(json.dumps(envelope, ensure_ascii=False).encode()) > 1536 * 1024:
            raise ValueError("Tool response exceeds budget; narrow the request")
        return envelope


def install_mcp(app, access):
    service = ToolService(access)
    server = Server("xin12306-knowledge")
    app.state.tools = service

    @server.list_tools()
    async def list_tools():
        identity = CURRENT_IDENTITY.get()
        if identity is None:
            raise AccessDenied("Authentication required", status=401)
        # ListToolsResult avoids clearing another request's SDK metadata cache.
        return types.ListToolsResult(tools=service.tools(identity))

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        try:
            identity = CURRENT_IDENTITY.get()
            if identity is None:
                raise AccessDenied("Authentication required", status=401)
            return await anyio.to_thread.run_sync(service.call, identity, name, arguments)
        except (AccessDenied, ValueError, jsonschema.ValidationError) as error:
            if name == "kb_identity" and isinstance(error, AccessDenied):
                return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text="Access denied")],
                                            structuredContent={"status": "denied", "nextAction": "REAUTHORIZE"})
            message = "Invalid tool arguments" if isinstance(error, jsonschema.ValidationError) else str(error)
            return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])
        except DependencyUnavailable as error:
            return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=str(error))],
                                        structuredContent={"status": error.status, "reason": str(error)})
        except Exception:
            return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text="Tool execution failed")])

    manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True)
    app.state.mcp_manager = manager

    class MemberEndpoint:
        async def __call__(self, scope, receive, send):
            # Each HTTP request carries its own bearer; protocol session IDs never convey identity.
            from kb_http_access import bearer
            context = access.authenticate(bearer(Request(scope)))
            marker = CURRENT_IDENTITY.set(context)
            try:
                await manager.handle_request(scope, receive, send)
            finally:
                CURRENT_IDENTITY.reset(marker)

    # 用两个精确的 ASGI 路由避免 Mount 对 /mcp 产生 307，客户端无需携带凭据跟随重定向。
    endpoint = MemberEndpoint()
    for path in ("/mcp", "/mcp/"):
        app.router.routes.append(Route(path, endpoint=endpoint, name="kb-mcp"))

    @app.get("/kb-api/tools")
    def available_tools(request: Request):
        return [tool.model_dump(by_alias=True, exclude_none=True) for tool in service.tools(request.state.auth)]

    @app.get("/healthz")
    def liveness():
        return {"status": "ok"}
