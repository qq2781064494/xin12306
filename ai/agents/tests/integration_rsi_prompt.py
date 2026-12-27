"""同行提示发布验收。seed 回放一次 v21 M025；canary 和 rollback 使用真实模型，每条仅一次。

从 ai/agents 运行 python -B -m tests.integration_rsi_prompt seed|canary|rollback。
所有会员、签名和数据库均为本次演示临时生成，不启动票务与工作进程。
"""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import httpx
import jwt
from jsonschema import Draft202012Validator
import sqlalchemy as sa

from benchmark.bank import load
from benchmark.score import grade
from travel.__main__ import migrate
from travel.api import create_app
from travel.common import digest, iso, uid
from travel.feedback import FeedbackConfig, flush, identity
from travel.interpret import PROMPT, SCHEMA, QUESTIONS
from travel.prompt_runtime import BASE_HASH, PromptRuntime
from travel.providers import ModelReply, evaluation_client
from travel.storage import Store, feedback_outbox as box

SOURCE = "results/luna-final-v21-test-single.jsonl"
FROZEN = "476d314bbe40db48b6e7f4096b568589510fc11475defb2b80a5ba82bb18a274"


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def archive():
    path = Path(__file__).resolve().parents[1] / SOURCE
    row, = (r for r in map(json.loads, path.read_text("utf-8").splitlines()) if r["id"] == "M025")
    item, = (i for i in load(["mandates"]) if i["id"] == "M025")
    check(digest(row) == FROZEN and row["input_hash"] == digest(item["input"]), "冻结原答或题面指纹不符")
    check(row["schema_hash"] == digest(SCHEMA) and row["contract_hash"] == digest([PROMPT, SCHEMA]),
          "基线协议已变化，不得冒用冻结原答")
    Draft202012Validator(SCHEMA).validate(row["prediction"])
    return row, item


class Capture:
    """记录实际传给 provider 的提示摘要；不注入评分答案，不重抽，不混用两种来源。"""

    def __init__(self, row, replay):
        self.replay, self.row = replay, row
        self.client = None if replay else evaluation_client()
        self.model = row["model"] if replay else self.client.model
        self.provider = row["provider"] if replay else self.client.provider
        self.reasoning_effort = row["reasoning_effort"] if replay else self.client.reasoning_effort
        self.calls = []

    async def complete(self, system, payload, schema):
        check(digest(payload) == self.row["input_hash"] and digest(schema) == self.row["schema_hash"],
              "模型请求偏离冻结输入")
        entry = {"prompt_hash": sha256(system.encode()).hexdigest()}
        self.calls.append(entry)
        if self.replay:
            check(system == PROMPT, "旧版原答只能用于内置提示")
            reply = ModelReply(json.dumps(self.row["prediction"], ensure_ascii=False))
        else:
            reply = await self.client.complete(system, payload, schema)
        entry["prediction"] = json.loads(reply.text)
        return reply


async def pair(call, config, target):
    # 仅在本次隔离库创建真实行程，按业务自身的伪名筛出所需桶，不手改任务标识或覆盖分流器。
    for _ in range(512):
        created = (await call("1", "trips", dict(alias="甲", title="同行提示测试", destination="上海虹桥",
                          date=iso(time.time() + 86400)[:10]))).raise_for_status().json()
        tid, sid = created["trip_id"], created["scope_id"]
        owner = identity(config, "1", tid, sid, (1, 0))
        bucket = int(owner["task_id"][:8], 16) % 100
        if target is not None and (bucket < 5) != target:
            continue
        trip = "trips/" + tid
        invite = (await call("1", trip + "/invitations", {})).raise_for_status().json()
        (await call("2", "invitations/" + invite["invitation_id"] + "/accept", dict(alias="乙"))).raise_for_status()
        return trip, sid, owner["task_id"], bucket
    raise RuntimeError("未能获得目标灰度桶")


def events(store, task_id):
    with store.transaction() as tx:
        return [e for e in tx.conn.scalars(sa.select(box.c.payload)) if e["task_id"] == task_id]


async def exercise(store, cfg, mode):
    row, item = archive()
    model = Capture(row, mode == "seed")
    runtime = None if model.replay else PromptRuntime.from_env(cfg)
    check(model.replay or runtime is not None, "请配置 GPRSI_RELEASE_TOKEN_FILE")
    secret = uid()
    app = create_app(store, None, None, secret, simulated=True, model=model, feedback=cfg, prompt_runtime=runtime)
    reports = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local/agent-api/") as api:
        async def call(who, path, body):
            now = int(time.time())
            assertion = jwt.encode(dict(sub=who, aud="xin12306-agent", iat=now, exp=now + 45),
                                   secret, algorithm="HS256")
            return await api.request("PUT" if path.endswith("mandate") else "POST", path, json=body,
                                     headers={"X-Agent-Assertion": assertion, "X-Operation-Id": uid()})

        for target in {"seed": [None], "canary": [True, False], "rollback": [True]}[mode]:
            trip, scope, task_id, bucket = await pair(call, cfg, target)
            response = await call("1", trip + "/me/interpret", dict(scope_id=scope, **item["input"]))
            check(len(model.calls) == len(reports) + 1, "模型调用次数偏离预算")
            shown, = events(store, task_id)
            facts, received = shown["facts"], model.calls[-1]
            check(received["prompt_hash"] == facts["prompt_hash"], "实际请求与反馈记录的提示指纹不一致")
            expected_arm = "canary" if mode == "canary" and target else "baseline"
            routed = (facts["arm"] == expected_arm and (facts["generation"] == 0) == model.replay
                      and (received["prompt_hash"] == BASE_HASH) == (expected_arm == "baseline"))
            result = dict(output_id=shown.get("output_id"), shown_id=shown["event_id"], bucket=bucket,
                          generation=facts["generation"], arm=facts["arm"], prompt_hash=received["prompt_hash"],
                          source_hash=facts["source_hash"], release_id=shown["release_id"], routing_ok=routed,
                          passed=False, raw_pass=False, http_status=response.status_code)
            reports.append(result)
            if not response.is_success:
                # 真实失败仍发送 output.failed；不得以重抽或伪造保存补足样本。
                result["error"] = facts["code"]
                continue
            answer = response.json()
            draft, checked = answer["draft_id"], answer["fields"]
            check(draft == shown["output_id"] and facts.get("access_evidence") is True, "缺少草稿或接驳证据")
            score = grade(item, {"prediction": received["prediction"]})
            check(score["final"]["fields"] == checked, "离线重判与正式 API 输出不一致")
            expected = item["expect"]["fields"]
            start_ok = checked.get("start") == expected["start"]
            clarification = QUESTIONS["start"] in answer["questions"]
            # 只按本人原意补齐或纠正字段，实际评分使用保存前的原答和校验结果。
            reason = "unspecified" if score["final_pass"] or clarification else "misunderstood"
            feedback = dict(latest_draft_id=draft, sources={k: draft for k in checked.keys() | expected.keys()},
                            applied=sorted(checked), reason=reason)
            if score["final_pass"]:
                feedback["rating"] = "good"
            body = dict(scope_id=scope, revision=0, feedback=feedback, **expected)
            (await call("1", trip + "/me/mandate", body)).raise_for_status()
            saved, = (e for e in events(store, task_id) if e["kind"] == "outcome.saved")
            check(saved["target_output_id"] == draft and saved["facts"].get("start_verified") is True,
                  "保存的起点与原文不一致")
            result.update(passed=score["final_pass"], raw_pass=score["raw_pass"],
                          raw_errors=score["raw_errors"], final_errors=score["final_errors"],
                          start_state=facts["start_state"], start_correct=start_ok, start_verified=True,
                          access_evidence=True, reason=reason, saved_id=saved["event_id"],
                          elapsed_ms=facts.get("elapsed_ms"), input_tokens=facts.get("input_tokens"),
                          output_tokens=facts.get("output_tokens"))
    accepted = await flush(store, cfg)
    valid = all(r["routing_ok"] and r["http_status"] == 200 for r in reports)
    if model.replay:
        valid = valid and not reports[0]["passed"] and reports[0].get("start_state") == "ABSENT"
    if mode == "canary":
        valid = valid and reports[0]["generation"] == reports[1]["generation"]
    return dict(mode=mode, origin=cfg.origin, source_id=item["id"], input_hash=row["input_hash"],
                schema_hash=row["schema_hash"], historical_record_hash=FROZEN if model.replay else None,
                model=model.model, effort=model.reasoning_effort, simulated_users=True, ticketing_calls=0,
                historical_replays=int(model.replay), fresh_model_calls=0 if model.replay else len(model.calls),
                confirmed_events=accepted, rows=reports, evidence_ok=valid and accepted == 2 * len(reports))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("seed", "canary", "rollback"))
    mode = parser.parse_args().mode
    config = FeedbackConfig.from_env(origin="replay" if mode == "seed" else "demo")
    if not config:
        raise SystemExit("请指定 GPRSI_FEEDBACK_URL 和 GPRSI_FEEDBACK_TOKEN_FILE")
    with TemporaryDirectory(prefix="travel-prompt-") as folder:
        store = Store("sqlite:///" + str(Path(folder) / "trip.db"))
        try:
            migrate(store)
            report = asyncio.run(exercise(store, config, mode))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if not report["evidence_ok"]:
                raise SystemExit(1)
        finally:
            store.engine.dispose()


if __name__ == "__main__":
    main()
