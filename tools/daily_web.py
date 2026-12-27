"""只提供同机同行计划和会员登录入口，不代理知识库、票务或后台管理服务。"""

import logging
from pathlib import Path
import re

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
import httpx
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn


DIST = Path(__file__).resolve().parents[1] / "frontend/web/dist"
HOSTS = ("127.0.0.1", "localhost")
PORT = 18028
PAGES = {"/", "/trips", "/login", "/welcome"}
MEMBER = {"/member/member/" + route for route in ("register", "login", "send-code")}
ASSET = re.compile(r"/(?:js|css|image|img|fonts)/(?:[\w-]+/)*[\w.-]+\.(?:js|css|png|jpg|jpeg|webp|svg|gif|woff2?|ttf|ico)", re.ASCII)
AGENT = re.compile(r"/agent-api/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+")
CONFIG = {"apiBase": "/", "knowledgeBase": "/kb-api", "features": {"localPlanning": True}}
app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(HOSTS), www_redirect=False)


@app.middleware("http")
async def local_only(request: Request, call_next):
    # 不信任代理头；验证端口、来源和多值头。浏览器同源 GET 通常没有 Origin，写请求必须有。
    headers = request.headers
    hosts, origins = headers.getlist("host"), headers.getlist("origin")
    # 管理页 4765 跳到同机 18028 时浏览器标记为 same-site。只放行站内顶层页面导航，
    # 不放宽任何 API、资源请求、嵌入页面或带 Origin 的跨端口访问。
    site = headers.getlist("sec-fetch-site")
    landing = (site == ["same-site"] and request.method == "GET" and request.url.path in PAGES
               and headers.getlist("sec-fetch-mode") == ["navigate"]
               and headers.getlist("sec-fetch-dest") == ["document"] and not origins)
    if (len(hosts) != 1 or hosts[0] not in (f"{name}:{PORT}" for name in HOSTS)
            or (origins and origins != ["http://" + hosts[0]])
            or (request.method not in ("GET", "HEAD") and not origins)
            or (site not in ([], ["none"], ["same-origin"]) and not landing)):
        return Response(status_code=403)
    # 所有 API 标识和构建文件名均为 ASCII；禁止编码斜杠、反斜杠和点段在两级代理间被重新解释。
    raw = request.scope["raw_path"]
    if b"%" in raw or b"\\" in raw or b"//" in raw or any(p in (b".", b"..") for p in raw.split(b"/")):
        return Response(status_code=400)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "font-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    )
    return response


async def proxy(request, path, agent):
    # 成员仅可直接提交自己的登录表单；原始 JWT 只转到独立网关，不转发 Cookie、断言或内部调用头。
    if request.method == "HEAD" or (not agent and request.method != "POST"):
        return Response(status_code=405)
    query = request.scope["query_string"]
    if query and not (agent and request.method == "GET" and path.endswith("/events")
                      and re.fullmatch(rb"after=[0-9]{1,19}", query)):
        return Response(status_code=400)
    allowed = ["host", "origin", "accept", "content-type"]
    if agent:
        allowed.extend(["token", "x-operation-id", "x-request-id", "idempotency-key"])
    if any(len(request.headers.getlist(name)) > 1 for name in allowed):
        return Response(status_code=400)
    # Host 和 Origin 必须是上方核验过的同一来源；不伪造已放行的其他页面来源。
    headers = {key: request.headers[key] for key in allowed if key in request.headers}
    if request.method != "GET" and headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return Response(status_code=415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            return Response(status_code=413)
        body.extend(chunk)
    if request.method == "GET" and body:
        return Response(status_code=400)
    # 不共用 Cookie jar、不读取系统代理、不跟随重定向。下游连接目标完全固定，不能从请求指定。
    url = ("http://127.0.0.1:18029" if agent else "http://127.0.0.1:8008") + path
    if query:
        url += "?" + query.decode("ascii")
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(120, connect=3)) as client:
            result = await client.request(request.method, url, headers=headers, content=bytes(body))
    except (httpx.HTTPError, UnicodeError):
        return JSONResponse({"detail": "本机服务连接失败"}, status_code=502)
    # 不允许下游设 Cookie、跳转到其他主机或把 HTML 错误页当成本机文档。
    if result.is_redirect or (result.content and "json" not in result.headers.get("content-type", "").lower()):
        return JSONResponse({"detail": "本机服务返回格式异常"}, status_code=502)
    return Response(result.content, status_code=result.status_code, media_type="application/json")


@app.api_route("/{resource:path}", methods=["GET", "HEAD", "POST", "PUT"])
async def serve(request: Request, resource: str):
    path = "/" + resource
    if path in MEMBER or AGENT.fullmatch(path):
        return await proxy(request, path, path not in MEMBER)
    if request.method not in ("GET", "HEAD"):
        return Response(status_code=404)
    if path == "/app-config.json":
        return JSONResponse(CONFIG)
    if path in PAGES:
        resource = "index.html"
    elif path != "/favicon.ico" and not ASSET.fullmatch(path):
        return Response(status_code=404)
    # 只从用户端的生产构建目录取文件，不暴露源码映射、其他应用、配置或目录外的符号链接。
    file = (DIST / resource).resolve()
    if not file.is_relative_to(DIST) or not file.is_file():
        return Response(status_code=404)
    return FileResponse(file)


if __name__ == "__main__":
    logging.disable(logging.INFO)
    if not (DIST / "index.html").is_file():
        raise SystemExit("请先构建 frontend/web/dist")
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False,
                access_log=False, log_level="critical")
