"""真实模型选择查询范围，再由正式Worker执行；票务/身份模拟，不计入独立留出。"""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from benchmark.audit import cli_version, mandate_evidence, workflow_hash
from benchmark.e2e import _Recorder, _Story, _Stop
from travel.common import Problem, digest
from travel.providers import EVAL_MODEL, evaluation_client
from travel.tool_plan import TRANSFER


PAYLOAD = dict(members={
    "A": ["我从北京南出发，可以中转。", dict(start="北京南", transfer=True)],
    "B": ["我从杭州东出发，不中转。", dict(start="杭州东", transfer=False)]},
    routes=[["A", "北京南", "G1", "06:30", "11:24", 55000, 4],
            ["B", "杭州东", "G1225", "10:02", "11:09", 7300, 3]],
    events=[["run"], ["sign", "A", "B"], ["run"], ["read", "active", "active_signed"]])
BUDGET = dict(steps=60, model_calls=8, seconds=240)


class ObservedStory(_Story):
    async def search(self, token, **kwargs):
        # 只观察交给票务适配器的查询范围；不改变模型输入、选择或库存响应。
        actor = next((a for a, mid in self.ids.items() if mid == token), None)
        self.searches.append(dict(actor=actor, transfer=kwargs["transfer"], exact=bool(kwargs.get("train_code"))))
        return await super().search(token, **kwargs)


async def main(output):
    version = await cli_version()
    client = evaluation_client(EVAL_MODEL, 60)
    record = _Recorder(client, BUDGET)
    checks, searches, plans = {}, [], {}
    # 先占用独立输出名，任何失败也保留；不自动重试或替换已保存的实验。
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as target:
        with TemporaryDirectory(prefix="tool-choice-story-") as directory:
            story = ObservedStory(directory, PAYLOAD, record)
            story.searches = searches
            try:
                async with asyncio.timeout(BUDGET["seconds"]):
                    await story.begin(PAYLOAD)
                    for i, event in enumerate(PAYLOAD["events"]):
                        record.event_index = i
                        await story.event(event)
                        record.metrics["completed_events"] += 1
                with story.store.transaction() as tx:
                    scope = tx.load(story.tid)["scopes"][story.sid]
                plans = {a: scope["tool_plans"][mid] for a, mid in story.ids.items()}
                model_plans = [e for e in record.trace if e.get("role") == "plan"]
                first_a = next(q for q in searches if q["actor"] == "A")
                chosen = plans["A"]["steps"]
                checks = dict(model_chose_plan=len(model_plans) == 1 and plans["A"]["status"] == "MODEL",
                    persisted_exact_model_choice=len(model_plans) == 1 and model_plans[0]["tools"] == chosen,
                    query_followed_choice=first_a["transfer"] == (TRANSFER in chosen),
                    direct_only_owner_respected=all(not q["transfer"] for q in searches if q["actor"] == "B"),
                    unique_plan_no_model_call=plans["B"]["status"] == "RULE" and plans["B"]["calls"] == 0,
                    both_confirmed=bool(scope["active"]) and len(scope["active"]["confirmed"]) == 2)
            except _Stop as exc:
                record.error = record.error or str(exc)
            except TimeoutError:
                record.error = record.error or "TIME_BUDGET"
            except Problem as exc:
                record.error = record.error or f"BUSINESS_{exc.status}"
            finally:
                story.store.engine.dispose()
        # 复用带盐委托证据核对，防止用默认transfer值掩盖真实模型的遗漏。
        evidence = mandate_evidence(dict(input=PAYLOAD), dict(mode="MODEL", trace=record.trace))
        checks["interpreted_mandates"] = evidence["raw_mandates_ok"] is True and evidence["system_mandates_ok"] is True
        record.metrics["elapsed_ms"] = round((time.monotonic() - record.started) * 1000)
        report = dict(kind="REAL_MODEL_WORKER_TOOL_SELECTION_WITH_SIMULATED_TICKETING", workflow_hash=workflow_hash(),
            input_hash=digest(PAYLOAD), cli=version, model=client.model, reasoning_effort=client.reasoning_effort,
            budget=BUDGET, checks=checks, error=record.error, metrics=record.metrics, trace=record.trace,
            searches=searches, plans={a: {k: p[k] for k in ("status", "steps", "calls")} for a, p in plans.items()},
            observed=story.observed, cleaned=not Path(directory).exists(),
            scope="Derived development scenario; not new independent holdout, no actual Java/MCP calls")
        report["passed"] = not record.error and bool(checks) and all(checks.values()) and report["cleaned"]
        json.dump(report, target, ensure_ascii=False, indent=2)
        target.write("\n")
    print(json.dumps({k: report[k] for k in ("passed", "error", "checks", "metrics", "plans", "searches", "cleaned")}, ensure_ascii=False))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args().output))
