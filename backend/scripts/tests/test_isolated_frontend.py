"""浏览器夹具的身份与挑战隔离，不启动 Docker、浏览器或真实模型。"""

import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import jwt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_frontend import create_app


class BrowserFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "index.html").write_text("<!doctype html><title>fixture</title>")
        grants = {"memory": {"11": {"accessToken": "memo_A"}, "22": {"accessToken": "memo_B"}},
                  "rule": {"11": {"token": "kb_A"}, "22": {"token": "kb_B"}}}
        path = self.root / "grants.json"
        path.write_text(json.dumps(grants))
        self.cfg = dict(gateway="http://127.0.0.1:18000", jwt="fixture-member-secret-" * 3, dist=str(self.root),
                        members=["11", "22"], credentials=str(path), control="fixture-control-" * 3,
                        finish_path=str(self.root / "finish"))
        app = create_app(self.cfg, redis_client=SimpleNamespace(get=lambda _: "aB12"))
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture")
        self.addAsyncCleanup(self.http.aclose)

    def headers(self, who="11", *, expiry=60):
        return {"token": jwt.encode(dict(id=int(who), exp=int(time.time()) + expiry), self.cfg["jwt"], algorithm="HS256")}

    async def test_only_the_logged_in_fixture_member_receives_their_own_grants(self):
        own = await self.http.get("/__fixture/grants?member=22", headers=self.headers())
        self.assertEqual(own.status_code, 200)
        self.assertEqual(own.json()["memory"]["credential"], "memo_A")
        self.assertNotIn("memo_B", own.text)
        self.assertEqual(own.headers["cache-control"], "no-store")
        for headers, status in (({}, 401), (self.headers("33"), 403), (self.headers(expiry=-1), 401)):
            self.assertEqual((await self.http.get("/__fixture/grants", headers=headers)).status_code, status)

    async def test_challenge_answer_requires_the_same_member_that_requested_the_image(self):
        original = httpx.AsyncClient

        async def gateway(request):
            self.assertEqual(request.url.host, "127.0.0.1")
            self.assertEqual(request.headers["origin"], "http://127.0.0.1:18020")
            return httpx.Response(200, content=b"jpeg-fixture", headers={"content-type": "image/jpeg"})

        key = "a" * 32
        with patch("isolated_frontend.httpx.AsyncClient", side_effect=lambda **kwargs: original(
                **kwargs, transport=httpx.MockTransport(gateway))):
            picture = await self.http.get("/business/kaptcha/image-code/" + key,
                                          headers=self.headers() | {"origin": "http://127.0.0.1:18020"})
            self.assertEqual(picture.status_code, 200)
            takeover = await self.http.get("/business/kaptcha/image-code/" + key, headers=self.headers("22"))
            self.assertEqual(takeover.status_code, 403)
        answer = await self.http.get("/__fixture/captcha/" + key, headers=self.headers())
        self.assertEqual(answer.json(), {"code": "aB12"})
        for headers, lookup, status in ((self.headers("22"), key, 403), ({}, key, 401),
                                         (self.headers(), "b" * 32, 403)):
            self.assertEqual((await self.http.get("/__fixture/captcha/" + lookup, headers=headers)).status_code, status)

    async def test_only_the_operator_control_can_close_the_temporary_stack(self):
        self.assertEqual((await self.http.post("/__fixture/close", headers=self.headers())).status_code, 403)
        self.assertFalse((self.root / "finish").exists())
        closed = await self.http.post("/__fixture/close", headers={"X-Fixture-Control": self.cfg["control"]})
        self.assertEqual(closed.status_code, 200)
        self.assertTrue((self.root / "finish").exists())


if __name__ == "__main__":
    unittest.main()
