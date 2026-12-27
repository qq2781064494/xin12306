"""一次性浏览器验收入口；业务请求原样转发实际网关，夹具端点不注册到生产服务。"""

import asyncio
import hmac
import json
from pathlib import Path
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
import httpx
import jwt
import redis
import uvicorn


def create_app(cfg, redis_client=None):
    gateway = httpx.URL(cfg["gateway"])
    if gateway.scheme != "http" or gateway.host != "127.0.0.1" or gateway.userinfo or gateway.query or gateway.fragment:
        raise ValueError("fixture requires an owned loopback gateway")
    dist = Path(cfg["dist"]).resolve()
    members = set(cfg["members"])
    images = {}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    cache = redis_client or redis.Redis(host="127.0.0.1", port=cfg["redis_port"], password=cfg["redis_password"],
                                        db=6, decode_responses=True, socket_timeout=2, socket_connect_timeout=2)

    def owner(request):
        headers = request.headers.getlist("token")
        if len(headers) != 1:
            raise HTTPException(401)
        try:
            claims = jwt.decode(headers[0], cfg["jwt"], algorithms=["HS256"])
            subject = str(claims["id"])
        except (jwt.InvalidTokenError, KeyError, TypeError):
            raise HTTPException(401) from None
        if subject not in members:
            raise HTTPException(403)
        return subject

    @app.middleware("http")
    async def private(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/app-config.json")
    def settings():
        return {"apiBase": "/", "knowledgeBase": "/kb-api"}

    @app.get("/__fixture/grants")
    def grants(request: Request):
        subject = owner(request)
        if not cfg.get("credentials"):
            raise HTTPException(404)
        data = json.loads(Path(cfg["credentials"]).read_text())
        # 根据真实登录 JWT 只选本人的已经签发授权，不接受请求里传另一个会员号。
        return {"memory": {"target": "trip-history", "credential": data["memory"][subject]["accessToken"]},
                "rule": {"target": "shuttle", "credential": data["rule"][subject]["token"]}}

    @app.get("/__fixture/captcha/{key}")
    async def answer(key: str, request: Request):
        subject = owner(request)
        if not re.fullmatch("[0-9a-f]{32}", key) or images.get(key) != subject:
            raise HTTPException(403)
        # 仅本次测试 Redis、本人经此入口取得的图片；仍由真实票务确认端点验码和消费。
        value = await asyncio.to_thread(cache.get, key)
        if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9]{4}", value):
            raise HTTPException(404)
        return {"code": value}

    @app.post("/__fixture/close")
    def close(request: Request):
        supplied = request.headers.get("X-Fixture-Control", "")
        if not hmac.compare_digest(supplied, cfg["control"]):
            raise HTTPException(403)
        Path(cfg["finish_path"]).touch()
        return {"closed": True}

    async def forward(request: Request):
        if len(await request.body()) > 1024 * 1024:
            raise HTTPException(413)
        path = request.url.path
        image_owner, image_key = None, None
        if path.startswith("/business/kaptcha/image-code/"):
            image_key = path.rsplit("/", 1)[-1]
            if not re.fullmatch("[0-9a-f]{32}", image_key):
                raise HTTPException(400)
            image_owner = owner(request)
            if image_key in images and images[image_key] != image_owner:
                raise HTTPException(403)
            if image_key not in images and len(images) >= 128:
                raise HTTPException(429)
            # 在外调前绑定，不能由另一个合成会员覆盖同一挑战的测试所有权。
            images[image_key] = image_owner
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in {"host", "content-length", "connection", "transfer-encoding"}}
        try:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=120) as http:
                response = await http.request(request.method, gateway.copy_with(path=path, query=request.url.query.encode()),
                                              headers=headers, content=await request.body())
        except httpx.HTTPError:
            return JSONResponse({"detail": "临时网关不可用"}, status_code=502)
        outgoing = {k: v for k, v in response.headers.items() if k.lower() not in
                    {"content-length", "transfer-encoding", "connection", "content-encoding"}}
        return Response(response.content, status_code=response.status_code, headers=outgoing)

    for prefix in ("member", "business", "agent-api", "ticketing-auth", "batch", "kb-api"):
        app.add_api_route("/" + prefix + "/{rest:path}", forward, methods=["GET", "POST", "PUT", "DELETE"])
    for folder in ("js", "css", "img"):
        if (dist / folder).is_dir():
            app.mount("/" + folder, StaticFiles(directory=dist / folder))

    @app.get("/favicon.ico")
    def favicon():
        return FileResponse(dist / "favicon.ico")

    @app.get("/{path:path}")
    def page(path: str):
        return FileResponse(dist / "index.html")

    return app


def serve(cfg):
    async def run():
        server = uvicorn.Server(uvicorn.Config(create_app(cfg), host="127.0.0.1", port=cfg["port"],
                                               access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve())
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("browser fixture did not bind")
            await asyncio.sleep(.01)
        # 只有本次进程真正取得端口后才发布就绪，不能误连原有同端口服务。
        (Path.cwd() / "ready").touch()
        await task
    asyncio.run(run())
