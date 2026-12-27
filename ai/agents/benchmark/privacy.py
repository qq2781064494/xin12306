"""会员视图与授权生命周期的隔离业务回放。只创建临时旅行与合成的会员身份。"""

import json
import secrets
import time
from tempfile import TemporaryDirectory

import httpx
import jwt

from travel.advisor import context
from travel.api import create_app
from travel.common import uid
from travel.storage import trips
from .runtime import _Replay, _subject


def task(row):
    data = row["input"]
    return dict(category="privacy", background="三名独立会员通过同行页协商，A 为发起人。",
                goal=row["goal"], utterance=data["request"],
                initial="同一去程，尚未签名；B 的预算和偏好仅自己可见；D 尚未入组。",
                visible="已加入成员可见授权公开的计划和本人的待办、收件记录，私人材料按成员和议题划分。",
                private={"A": "发起去程，不参与 B 与 C 的独立返程", "B": "独立预算和本人资料",
                         "C": "只获邀参与对应议题", "D": "尚无行程授权"},
                tools=[], permissions=["按各自会话操作", "登记本人临时查票委托时允许核实身份"],
                events=[" ".join(event) for event in data["events"]], forbidden=[row["forbidden"]],
                constraints=[row["why"], "仅使用模拟身份和本地事务，不向外部发送会员数据。"],
                budget={"steps": len(data["events"]), "model_calls": 0, "seconds": 5}, failure=row["skill"])


class Members(_Replay):
    def seed(self, data):
        super().seed(data)
        self.bridge = 0
        self.app = create_app(self.store, self, self.vault, self.secret)
        self.secret_event = "PERSONAL_NOTICE"
        with self.store.transaction() as tx:
            trip = tx.load(self.tid)
            s = trip["scopes"][self.sid]
            s["mandates"][self.ids["B"]]["budget"] = 48899
            tx.emit(trip, self.secret_event, [self.ids["B"]])
            tx.save(trip)

    async def validate_access(self, token, subject):
        self.bridge += 1
        return await super().validate_access(token, subject)

    async def operation(self, http, actor, event):
        method, path, body = "POST", "trips/" + self.tid, {}
        now = int(time.time())
        token = jwt.encode(dict(sub=_subject(actor), aud="xin12306-agent", iat=now, exp=now+30),
                           self.secret, algorithm="HS256")
        headers = {"X-Agent-Assertion": token, "X-Operation-Id": uid()}
        match event:
            case "mine" | "public" | "feed" | "list":
                method = "GET"
                path = "trips" if event == "list" else path + {"mine": "/me", "public": "", "feed": "/events"}[event]
            case "pause" | "leave" | "resume":
                path += "/me/" + event
            case "return":
                path += "/scopes"
                body = dict(title="返程", participants=[self.ids["B"], self.ids["C"]],
                            date="2031-03-24", destination="苏州北")
            case "invite":
                path += "/invitations"
            case "join":
                path, body = "invitations/" + self.invite + "/accept", {"alias": actor}
            case "grant" | "renew" | "return_mandate":
                if event != "renew":
                    self.access = "tmcp_" + secrets.token_urlsafe(32)
                    self.tokens[self.access] = (actor, self.now + 120)
                    self.op = uid()
                headers["X-Operation-Id"] = self.op
                method, body = "PUT", dict(access_token=self.access)
                if event == "return_mandate":
                    path += "/me/mandate"
                    body.update(scope_id=self.rid, revision=0, start="上海虹桥")
                else:
                    path += "/me/access"
            case "hide":
                method, path = "PUT", path + "/me/mandate"
                body = dict(scope_id=self.sid, start="杭州东", share=False, revision=1)
            case "packet":
                with self.store.transaction() as tx:
                    s = tx.load(self.tid)["scopes"][self.sid]
                    packet, _ = context(s, self.ids[actor], tx.now)
                return dict(budget="48899" in json.dumps(packet), identities=any(
                    mid in json.dumps(packet) for mid in self.ids.values()))
            case "expire":
                self.now += 121
                return "advanced"
            case _:
                raise ValueError("未知会员事件")
        response = await http.request(method, path, headers=headers, json=body if method != "GET" else None)
        data = response.json()
        if "tmcp_" in response.text or self.secret in response.text or token in response.text:
            return "credential_exposed"
        if not response.is_success:
            return response.status_code
        if event == "mine":
            return dict(scopes=len(data["scopes"]), own_budget="48899" in response.text,
                        granted=data["has_access"], owner=data["is_owner"])
        if event == "public":
            return dict(scopes=len(data["scopes"]), private_fields=any(k in response.text for k in
                        ('"mandate"', '"grant"', '"subject"', '"budget"', '"ticket_id"')))
        if event == "feed":
            return dict(personal=self.secret_event in response.text, returning="返程" in response.text)
        if event == "list":
            return len(data["trips"])
        if event == "return":
            self.rid = data["scope_id"]
        if event == "invite":
            self.invite = data["invitation_id"]
        return response.status_code


async def replay(payload):
    with TemporaryDirectory(prefix="travel-private-") as folder:
        data = dict(auth=True, routes=[["A","北京南","G1","06:30","11:24"],
                    ["B","杭州东","G1225","10:02","11:09"],["C","嘉兴南","G7572","10:31","11:05"]])
        fixture = Members(folder, data)
        try:
            fixture.seed(data)
            transport = httpx.ASGITransport(app=fixture.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://offline/agent-api/") as http:
                result = [await fixture.operation(http, *event) for event in payload["events"]]
            with fixture.store.transaction() as tx:
                state = tx.conn.scalar(trips.select().with_only_columns(trips.c.state))
            return dict(responses=result, checks=fixture.bridge, plain_grant="tmcp_" in json.dumps(state))
        finally:
            fixture.store.engine.dispose()
