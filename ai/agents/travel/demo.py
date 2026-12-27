"""本机同行演示：仅模拟网关身份与查票，协商、计划、权限和任务均运行正式实现。"""

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import jwt
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api import create_app
from .common import SH, iso, on_day, uid
from .feedback import FeedbackConfig, sender
from .live import running
from .prompt_runtime import PromptRuntime
from .storage import Store, schema
from .worker import Worker

# 方案 A/B/C 的时刻取自 2026-12-20 运行图快照，按输入日期复用。
# 仅提供二等座示例，价格（分）及库存为演示值，不涉及任何外部服务。
SAMPLES = (
    ("G1", "北京南", "上海虹桥", "06:30", "11:24", 55000),
    ("G7", "北京南", "上海虹桥", "09:00", "13:37", 55000),
    ("G1225", "杭州东", "上海虹桥", "10:02", "11:09", 7300),
    ("G1584", "杭州东", "上海虹桥", "13:07", "14:00", 7300),
    ("G7572", "杭州东", "上海虹桥", "09:58", "11:05", 7300),
    ("G7572", "嘉兴南", "上海虹桥", "10:31", "11:05", 3800),
    ("G7477", "南京南", "诸暨", "09:33", "11:21", 14500),
    ("G1661", "南京南", "诸暨", "08:32", "10:23", 14500),
    ("G1377", "杭州东", "诸暨", "10:29", "10:51", 3100),
    ("G1301", "杭州东", "诸暨", "11:21", "11:45", 3100),
    ("G1377", "上海虹桥", "杭州东", "09:28", "10:25", 7300),
    ("G1301", "上海虹桥", "杭州东", "10:18", "11:19", 7300),
)


class DemoTickets:
    async def search(self, token, *, date, start, end, seat_type, transfer, train_code=None):
        options = []
        for train, origin, destination, depart, arrive, price in SAMPLES:
            if (start, end, seat_type) != (origin, destination, "2") or train_code and train != train_code:
                continue
            leg = dict(train=train, start=start, end=end, seat=seat_type, price=price, stock=5, run_date=date,
                       departure=on_day(date, depart).isoformat(), arrival=on_day(date, arrive).isoformat())
            options.append({"legs": [leg]})
        return dict(options=options, observed_at=iso(time.time()), coverage="DEMO", truncated=False)


async def seed(app, worker, tokens):
    """通过真实 API 和 Worker 回放两个模拟会员的历史，停在联合改车待签状态。"""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        async def call(user, method, path, body=None):
            response = await client.request(method, "/agent-api" + path, json=body,
                                            headers={"token": tokens[user], "X-Operation-Id": uid()})
            return response.raise_for_status().json()

        async def settle():
            # 仅处理立即到期的工作；未来的核验、签字超时仍由后台 Worker 接管。
            while await worker.once():
                pass

        tomorrow = (datetime.now(SH).date() + timedelta(days=1)).isoformat()
        created = await call("1", "POST", "/trips", dict(title="上海虹桥会合", alias="小林", date=tomorrow,
                                                        destination="上海虹桥", latest="14:00"))
        trip = "/trips/" + created["trip_id"]
        scope_id = created["scope_id"]
        invite = await call("1", "POST", trip + "/invitations", {})
        await call("2", "POST", "/invitations/" + invite["invitation_id"] + "/accept", {"alias": "小陈"})
        for user, start, earliest in (("1", "北京南", "06:30"), ("2", "杭州东", "10:02")):
            await call(user, "PUT", trip + "/me/mandate", dict(scope_id=scope_id, revision=0, start=start,
                                                              earliest=earliest, latest="14:00", share=True))
        await settle()
        first = (await call("1", "GET", trip))["scopes"][0]["pending"]
        for user in ("1", "2"):
            await call(user, "POST", "/proposals/" + first["id"] + "/decisions",
                       dict(decision="CONFIRM", digest=first["digest"]))
        await settle()
        own = (await call("1", "GET", trip + "/me"))["scopes"][0]
        changed = next(p for p in own["options"] if p["legs"][0]["train"] == "G7")
        await call("1", "POST", "/scopes/" + scope_id + "/proposals",
                   dict(option_id=changed["id"], base_version=first["version"]))
        await settle()


def demo_app(store, dist, model=None, *, feedback=None, prompt_runtime=None, live=None):
    secret = secrets.token_urlsafe(48)
    tokens = {user: secrets.token_urlsafe(32) for user in ("1", "2", "3")}
    tickets = DemoTickets()
    worker = Worker(store, tickets, None, simulated=True, model=model)

    @asynccontextmanager
    async def lifespan(app):
        await seed(app, worker, tokens)
        task = asyncio.create_task(worker.serve(0.5))
        try:
            # 挂载的子应用不会自动启动 lifespan，演示进程由外层一并托管发送器。
            async with running(store, live) if live else sender(store, feedback):
                yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def local_gateway(request, call_next):
        # 模拟身份只在本次进程有效；外部断言和真实会员凭据都不得进入此入口。
        if request.url.path.startswith("/agent-api/"):
            user = next((u for u, token in tokens.items() if request.headers.getlist("token") == [token]), None)
            if not user or "x-agent-assertion" in request.headers:
                return JSONResponse({"detail": "请重新进入演示会话"}, status_code=401)
            now = int(time.time())
            assertion = jwt.encode(dict(sub=user, iat=now, exp=now + 30, aud="xin12306-agent"), secret, algorithm="HS256")
            headers = [(name, value) for name, value in request.scope["headers"] if name != b"token"]
            request.scope["headers"] = headers + [(b"x-agent-assertion", assertion.encode("ascii"))]
        return await call_next(request)

    @app.get("/")
    def index():
        return RedirectResponse("/demo/1")

    @app.get("/demo/{user}")
    def enter(user: str):
        if user not in tokens:
            return JSONResponse({"detail": "没有该演示会员"}, status_code=404)
        # 每个标签页独立保存演示身份，复用用户端已有的登录拦截器。
        member = json.dumps(dict(mobile="演示会员 " + user, token=tokens[user], demo=user))
        return HTMLResponse('<!doctype html><meta charset="utf-8"><script>'
                            f'sessionStorage.setItem("MEMBER", JSON.stringify({member}));'
                            'location.replace("/trips");</script>', headers={"Cache-Control": "no-store"})

    @app.get("/app-config.json")
    def settings():
        return {"apiBase": "/", "knowledgeBase": "/kb-api"}

    @app.get("/trips")
    def page():
        return FileResponse(dist / "index.html")

    @app.get("/favicon.ico")
    def favicon():
        return FileResponse(dist / "favicon.ico")

    for folder in ("css", "js"):
        app.mount("/" + folder, StaticFiles(directory=dist / folder))
    app.mount("/", create_app(store, tickets, None, secret, simulated=True, model=model, feedback=feedback,
                              prompt_runtime=prompt_runtime, live=live, entry="standalone"))
    return app


def run(port, model=None):
    # 只读用户端的构建产物；演示进程结束时连同临时任务库一起释放。
    dist = Path(__file__).resolve().parents[3] / "frontend/web/dist"
    if not (dist / "index.html").is_file():
        raise SystemExit("请先在 frontend/web 执行 npm run build-web-prod")
    with TemporaryDirectory(prefix="xin12306-demo-") as directory:
        store = Store("sqlite:///" + str(Path(directory) / "demo.db"))
        try:
            schema.create_all(store.engine)
            # 只有显式配置只读凭据的演示服务允许拉取提示；正式 API 永远使用内置提示。
            feedback = FeedbackConfig.from_env(origin="demo")
            app = demo_app(store, dist, model, feedback=feedback, prompt_runtime=PromptRuntime.from_env(feedback))
            uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
        finally:
            store.engine.dispose()
