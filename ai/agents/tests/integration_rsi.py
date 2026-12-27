"""从 v21 冻结原答经正式 ASGI 接口与发件箱，向本机 GPRSI 发送两组明确标记的回放事件。

在 ai/agents 运行 python -B -m tests.integration_rsi。
必须设置 GPRSI_FEEDBACK_URL 和 GPRSI_FEEDBACK_TOKEN_FILE；不用正式会员库、模型或票务服务。
"""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import httpx
import jwt
from jsonschema import Draft202012Validator
import sqlalchemy as sa

from benchmark.bank import load
from travel.__main__ import migrate
from travel.api import create_app
from travel.common import digest, iso, uid
from travel.feedback import FeedbackConfig, flush
from travel.interpret import PROMPT, SCHEMA
from travel.providers import ModelReply
from travel.storage import Store, feedback_outbox as box

SOURCE = "results/luna-final-v21-test-single.jsonl"
FINGERPRINT = "ba5428d8fe30c150455ffceb319ccd557336ff3026a179b0e41b0198adbde4e3"


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


class HistoricalResponse:
    """只能回放真实采集过的那份题面与响应，绝不回落到新模型或合成答复。"""

    def __init__(self):
        source = Path(__file__).resolve().parents[1] / SOURCE
        self.row, = (r for r in map(json.loads, source.read_text().splitlines()) if r["id"] == "M012")
        self.item, = (i for i in load(["mandates"]) if i["id"] == "M012")
        check(digest(self.row) == FINGERPRINT, "v21 M012 首答指纹不符")
        check(self.row["input_hash"] == digest(self.item["input"]), "M012 题面已变化")
        check(self.row["contract_hash"] == digest([PROMPT, SCHEMA]) and self.row["schema_hash"] == digest(SCHEMA),
              "线上契约已变化，不能用旧协议伪装本次回放")
        Draft202012Validator(SCHEMA).validate(self.row["prediction"])
        self.model, self.provider = self.row["model"], self.row["provider"]
        self.reasoning_effort = self.row["reasoning_effort"]
        self.replays = 0

    async def complete(self, system, payload, schema):
        check(system == PROMPT and schema == SCHEMA and digest(payload) == self.row["input_hash"],
              "回放请求与冻结输入不符")
        self.replays += 1
        # 不把历史运行的 token 计入本轮新调用。
        return ModelReply(json.dumps(self.row["prediction"], ensure_ascii=False))


async def exercise(store, config):
    model = HistoricalResponse()
    secret = uid()
    app = create_app(store, None, None, secret, simulated=True, model=model, feedback=config)
    # ASGI 客户端不启动后台 lifespan，故可在指定检查点明确核对一次真实投递。
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local/agent-api/") as api:
        async def call(who, path, body, op=None):
            now = int(time.time())
            assertion = jwt.encode(dict(sub=who, aud="xin12306-agent", iat=now, exp=now + 30),
                                   secret, algorithm="HS256")
            headers = {"X-Agent-Assertion": assertion, "X-Operation-Id": op or uid()}
            method = "PUT" if path.endswith("mandate") else "POST"
            r = await api.request(method, path, json=body, headers=headers)
            return r.raise_for_status().json()

        created = await call("1", "trips", dict(alias="甲", title="同行回放", destination="上海虹桥",
                                                date=iso(time.time() + 86400)[:10]))
        trip = "trips/" + created["trip_id"]
        scope = created["scope_id"]
        invite = await call("1", trip + "/invitations", {})
        await call("2", "invitations/" + invite["invitation_id"] + "/accept", dict(alias="乙"))
        expected = model.item["expect"]["fields"]
        check(expected == {"budget": 26805, "seat_type": "3"}, "M012 参考答案已变化")
        cases = []
        for who, reason, budget in (("1", "misunderstood", expected["budget"]), ("2", "changed_mind", 28000)):
            query = dict(scope_id=scope, **model.item["input"])
            op = uid()
            answer = await call(who, trip + "/me/interpret", query, op)
            check(answer == await call(who, trip + "/me/interpret", query, op), "提取重试未命中旧收据")
            draft = answer["draft_id"]
            check(answer["fields"] == {"seat_type": "3"}, "当前程序未复现预算遗漏，停止旧版验收")
            feedback = dict(sources={"budget": draft, "seat_type": draft}, applied=["seat_type"],
                            reason=reason, latest_draft_id=draft)
            body = dict(scope_id=scope, revision=0, start="北京南", **answer["fields"], budget=budget, feedback=feedback)
            op = uid()
            saved = await call(who, trip + "/me/mandate", body, op)
            check(saved["revision"] == 1 and saved == await call(who, trip + "/me/mandate", body, op),
                  "保存重试未命中旧收据")
            cases.append(dict(draft_id=draft, reason=reason, saved_budget=budget))
    check(model.replays == 2, "提取重试触发了多余的模型回放")
    with store.transaction() as tx:
        rows = tx.conn.scalars(sa.select(box.c.payload)).all()
    check(len(rows) == 4 and all(r["origin"] == "replay" for r in rows), "重试导致重复反馈或来源标识错误")
    check(len({r["actor_id"] for r in rows}) == 2, "两位会员没有隔离")
    for case in cases:
        shown, = (r for r in rows if r.get("output_id") == case["draft_id"])
        result, = (r for r in rows if r.get("target_output_id") == case["draft_id"])
        check(shown["task_id"] == result["task_id"] and shown["actor_id"] == result["actor_id"], "事件归属错误")
        check(shown["facts"]["evidence"] == dict(unit="fen", cents=26805)
              and shown["facts"]["budget_state"] == "ABSENT"
              and result["facts"]["saved"]["budget"] == case["saved_budget"]
              and result["facts"]["reason"] == case["reason"], "业务证据或模拟纠正不匹配")
        case.update(shown_id=shown["event_id"], saved_id=result["event_id"], release_id=shown["release_id"],
                    raw=shown["facts"]["raw"], checked=shown["facts"]["checked"], applied=result["facts"]["applied_fields"])
    accepted = await flush(store, config)
    check(accepted == 4, f"GPRSI 仅确认 {accepted}/4 个事件，请核对本机服务与绑定")
    check(await flush(store, config) == 0, "已确认事件被再次投递")
    return dict(origin="replay", source=SOURCE, source_id=model.item["id"], record_hash=FINGERPRINT,
                input_hash=model.row["input_hash"], schema_hash=model.row["schema_hash"],
                source_workflow=model.row["workflow_hash"], source_hash=shown["facts"]["source_hash"],
                model=model.model, simulated_users=2, historical_replays=model.replays, fresh_model_calls=0,
                ticketing_calls=0, confirmed_events=accepted, duplicate_business_writes=0, cases=cases)


def main():
    config = FeedbackConfig.from_env(origin="replay")
    if not config:
        raise SystemExit("请设置 GPRSI_FEEDBACK_URL 和 GPRSI_FEEDBACK_TOKEN_FILE")
    with TemporaryDirectory(prefix="travel-rsi-") as path:
        store = Store("sqlite:///" + str(Path(path) / "travel.db"))
        try:
            migrate(store)
            print(json.dumps(asyncio.run(exercise(store, config)), ensure_ascii=False, indent=2))
        finally:
            store.engine.dispose()


if __name__ == "__main__":
    main()
