"""用户端案例B/C的可重复种子；身份/票务模拟，API、Worker和领域实现不替换。"""

import argparse
from datetime import datetime, timedelta
from functools import partial

import httpx

from travel import demo
from travel.common import SH, uid


async def seed_case(case, app, worker, tokens):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as http:
        async def call(who, method, path, body=None):
            response = await http.request(method, "/agent-api" + path, json=body,
                headers={"token": tokens[who], "X-Operation-Id": uid()})
            response.raise_for_status()
            return response.json()

        async def drain():
            # 只处理到期工作，未来的答复/过期仍由真实后台Worker接管，不推进业务时钟。
            for _ in range(100):
                if not await worker.once():
                    return
            raise RuntimeError("fixture did not settle within its step budget")

        day = (datetime.now(SH).date() + timedelta(days=1)).isoformat()
        created = await call("1", "POST", "/trips", dict(alias="林同学", title="诸暨并改核对" if case == "B" else "上海陪同协商",
            destination="诸暨" if case == "B" else "上海虹桥", date=day, latest="14:00", max_gap=30))
        resource, sid = "/trips/" + created["trip_id"], created["scope_id"]
        people = (("1", "南京南", "林同学"), ("2", "杭州东", "陈同学")) if case == "B" else (
                  ("1", "北京南", "林同学"), ("2", "杭州东", "陈同学"), ("3", "嘉兴南", "周同学"))
        for who, _, alias in people[1:]:
            invitation = await call("1", "POST", resource + "/invitations", {})
            await call(who, "POST", "/invitations/" + invitation["invitation_id"] + "/accept", dict(alias=alias))
        for who, start, _ in people:
            await call(who, "PUT", resource + "/me/mandate", dict(scope_id=sid, revision=0, start=start,
                earliest="00:00", latest="14:00", share=True,
                solo_wait=15 if case == "C" and who == "2" else 30, accompanied_wait=30))
        await drain()

        async def shared():
            return (await call("1", "GET", resource))["scopes"][0]

        async def choose(who, train):
            own = (await call(who, "GET", resource + "/me"))["scopes"][0]
            option = next(p for p in own["options"] if p["legs"][-1]["train"] == train)
            current = await shared()
            await call(who, "POST", "/scopes/" + sid + "/proposals", dict(option_id=option["id"],
                base_version=(current["active"] or {}).get("version", 0)))

        if case == "B":
            await choose("1", "G7477")
            await choose("2", "G1377")
            await drain()
        before = await shared()
        pending = before["pending"]
        if not pending or pending["gap"] != (30 if case == "B" else 19):
            raise RuntimeError("unexpected initial fixture plan")
        for who, _, _ in people:
            await call(who, "POST", "/proposals/" + pending["id"] + "/decisions",
                       dict(decision="CONFIRM", digest=pending["digest"]))
        await drain()
        if not (await shared())["active"]:
            raise RuntimeError("baseline did not pass verification")
        if case == "B":
            # 同一生效基线下分别提出两个合法单改；不直接改公共条款或数据库。
            await choose("1", "G1661")
            await choose("2", "G1301")
        else:
            await choose("2", "G7572")
        await drain()
        after = await shared()
        if case == "B":
            if any(p["gap"] > 30 for p in after["alternatives"]) or not after["pending"]:
                raise RuntimeError("conflicting merge was published")
        else:
            own = await call("3", "GET", resource + "/me")
            if after["pending"] or not any(c["status"] == "PENDING" for c in own["commitments"]):
                raise RuntimeError("missing explicit companion decision")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("B", "C"), required=True)
    parser.add_argument("--port", type=int, default=18022)
    args = parser.parse_args()
    # 只替换演示入口的装配函数；正式travel api/worker与原demo seed均不写入任何变更。
    demo.seed = partial(seed_case, args.case)
    demo.run(args.port)


if __name__ == "__main__":
    main()
