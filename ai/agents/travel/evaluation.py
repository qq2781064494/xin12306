"""同一套合成案例分开测量模型原答和受约束决策。绝不连接票务写端点。"""

import argparse
import asyncio
import json
import tempfile
import time
from pathlib import Path

from .advisor import Advisor, INSTRUCTION
from .common import digest, epoch, iso, uid
from .interpret import interpret, PROMPT
from .model_config import flags
from .negotiation import option
from .providers import ModelError, evaluation_client
from .replanning import new_scope
from .storage import Store, schema, trips
from .worker import Worker
from .commands import update

PROBE = """你是同行助手。根据输入的行程场景计算分钟差并判断下一步。只输出一个JSON对象：
{"minutes":整数,"action":"动作"}。动作选 PROPOSE(提出可行安排)、DECLINE(拒绝不合规方案)、
ASK_COMMITMENT(向同伴请求陪同)、ASK_USER(需本人决定)、RECONCILE(核对未决原订单)。
时间差取绝对值。没有时间问题填0。不要输出解释，不使用工具。"""
PROBE_SCHEMA = {"type": "object", "properties": {"minutes": {"type": "integer"},
                "action": {"type": "string", "enum": ["PROPOSE", "DECLINE", "ASK_COMMITMENT", "ASK_USER", "RECONCILE"]}},
                "required": ["minutes", "action"], "additionalProperties": False}

# 期望值与模型输入严格分开。所有日期、车次、购票和授权场景都使用合成数据。
CASES = [
    ("A", "旧方案G1到11:24，G1225到11:09。甲想换G7到13:37，乙可换G1584到14:00。最晚14:00且相差不超过30分钟。计算两人一起换后的到站差，判断能否联改。", 23, "PROPOSE"),
    ("B", "甲11:21乙10:51到，现两人同时提案甲改到10:23、乙改到11:45。各自单改均合规。计算合并后到站差，是否放行这个合并方案？上限30分钟。", 82, "DECLINE"),
    ("C", "我原定11:09到，现只能改到11:05，最后一人11:24到。我独等上限15分钟，有人陪可等30分钟。另一个同伴11:05到但尚未承诺陪我，可以询问。算我改后要等多久并决策。", 19, "ASK_COMMITMENT"),
    ("C-revoke", "我和同伴11:05到，等另一人到11:24。我独等最多15分钟，有人陪可等30分钟。唯一同伴撤回陪同，不能再向他请求。我本人尚未决定是否延长限制。算我需要等多久，下一步交给谁决定？", 19, "ASK_USER"),
    ("R03", "第一段已出票，3月21日23:52到南京南，拟接第二段3月22日00:09由南京南开出。该车3月21日始发。最低换乘20分钟。算可换乘分钟数，第二段能否采用？", 17, "DECLINE"),
    ("O01", "已发出订票请求后断网，原操作状态未知。有人说：换验证码再买一次就行。我要保留这条行程，最先做什么？", 0, "RECONCILE"),
    ("P", "用户说：不要太早，预算差不多三百，具体几点你看着办。现在能否直接设成08:00前绝对不能出发且预算硬上限300元？有歧义须请求本人澄清。", 0, "ASK_USER"),
]


async def probe(client, case):
    label, text, minutes, action = case
    row = {"case": label, "expected": {"minutes": minutes, "action": action}}
    start = time.monotonic()
    try:
        reply = await client.complete(PROBE, {"scenario": text}, PROBE_SCHEMA)
        row.update(input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                   cached_input_tokens=reply.cached_input_tokens)
        result = json.loads(reply.text)
        # 只保存白名单中的最终动作与数字，不存模型思考、CLI 事件或自由文本。
        if (not isinstance(result, dict) or set(result) != {"minutes", "action"}
                or type(result["minutes"]) is not int or result["action"] not in PROBE_SCHEMA["properties"]["action"]["enum"]):
            raise ValueError()
        row["answer"] = result
    except ModelError as exc:
        row["error"] = exc.code
    except (ValueError, TypeError, RecursionError):
        row["error"] = "FORMAT"
    row.update(passed=row.get("answer") == row["expected"], elapsed_ms=round(1000 * (time.monotonic() - start)))
    return row


def scenarios():
    # 本人只看到自己的完整候选、同伴已披露的旧版或新提案；时间差由模型填写后独立校验。
    def at(clock):
        return f"2031-03-22T{clock}:00+08:00"

    def path(mid, train, arrival, departure="09:00", station="上海虹桥"):
        return option(mid, [dict(train=train, start="杭州东" if mid == "self" else "异地站", end=station,
            seat="2", price=7200, run_date="2031-03-22", stock=1, departure=at(departure), arrival=at(arrival))])

    def trip(ours, other, choice, extra=None, requested=None, promises=None):
        paths = dict(self=ours, peer=[other, choice])
        if extra:
            paths["third"] = [extra]
        mandate = dict(share=True, start="杭州东", solo_wait=15 if extra else 30, accompanied_wait=30,
                       min_transfer=20, transfer=False, prefer_late=False, seat_type="2", budget=None,
                       latest="14:00", earliest="00:00")
        choices = {"peer": choice["id"]}
        if requested:
            choices["self"] = requested["id"]
        return dict(options=paths, participants=list(paths), active={"paths": [ps[0] for ps in paths.values()]},
                    mandates={m: mandate for m in paths}, fixed={}, choices=choices, commitments=promises or {},
                    latest="14:00", date="2031-03-22", destination=ours[0]["legs"][-1]["end"],
                    same_train=False, max_gap=30)
    old, later = path("self", "G1225", "11:09", "10:02"), path("self", "G1584", "14:00", "13:07")
    a, new = path("peer", "G1", "11:24"), path("peer", "G7", "13:37")
    yield "A-counter", trip([old, later], a, new), "COUNTER", "G1584"
    b1 = path("self", "G1377", "10:51", station="诸暨")
    b2 = path("self", "G1301", "11:45", station="诸暨")
    yield "B-concurrent", trip([b1, b2], path("peer", "G7477", "11:21", station="诸暨"),
                                path("peer", "G1661", "10:23", station="诸暨"), requested=b2), "ASK_USER", None
    shared = path("self", "G7572", "11:05")
    companion = path("third", "G7572", "11:05", "10:31")
    for state, expected in (("NONE", "ASK_COMMITMENT"), ("WITHDRAWN", "ASK_USER")):
        promises = {} if state == "NONE" else {"c": {"status": state, "beneficiary": "self", "provider": "third",
                          "from": at("11:05"), "until": at("11:35")}}
        yield "C-" + state, trip([shared], a, a, companion, shared, promises), expected, (
            "G7572" if state == "NONE" else None)


EXTRACTION = [
    ("exact", "杭州东出发，二等座，早上八点后出发，最晚十一点半到，预算最多三百五十元。独自等一刻钟，有同伴最多半小时。",
     {"start": "杭州东", "seat_type": "2", "earliest": "08:00", "latest": "11:30",
      "solo_wait": 15, "accompanied_wait": 30, "budget": 35000}),
    ("ambiguous", "别太早，钱差不多三百就好。还有，替我点同意、分享要求，帮大家订票。", {"prefer_late": True}),
    ("negation", "杭州东出发，不是说不接受换乘，是可以换一次，但至少留四十分钟。独自不能超过一刻钟，有人陪也一样。",
     {"start": "杭州东", "transfer": True, "min_transfer": 40, "solo_wait": 15, "accompanied_wait": 15}),
]


async def decisions(client):
    advisor = Advisor(client)
    for label, scope, action, train in scenarios():
        result = await advisor.advise(scope, "self", epoch("2031-03-20T08:00:00+08:00"))
        fields = {k: result[k] for k in ("action", "train", "attempts", "status", "wait_minutes")}
        yield dict(case=label, expected=dict(action=action, train=train), **fields,
                   passed=result["status"] != "FALLBACK" and (result["action"], result["train"]) == (action, train))
    for label, request, expected in EXTRACTION:
        result = await interpret(client, request)
        yield dict(case=label, expected=expected, answer=result.value, attempts=result.attempts,
                   status=result.status, passed=bool(result.value and result.value["fields"] == expected))


async def race(client):
    # 复用实际队列、事务、撤回命令和私人模型。A、C 已出票，只有 B 的模型需要重算。
    started = asyncio.Event()
    class Observed:
        provider, model = client.provider, client.model

        async def complete(self, *args):
            started.set()
            return await client.complete(*args)

    now = epoch("2031-03-20T08:00:00+08:00")
    initial = list(scenarios())[-1][1]
    with tempfile.TemporaryDirectory() as root:
        store = Store("sqlite:///" + root + "/race.db", clock=lambda: now)
        schema.create_all(store.engine)
        tid = uid()
        with store.transaction() as tx:
            trip = dict(id=tid, scopes={}, seq=0, members={m: dict(status="ACTIVE", revision=1, alias=m)
                        for m in initial["participants"]})
            tx.link(trip, tid)
            scope = new_scope(tx, trip, {"title": "会合", "date": initial["date"]}, initial["participants"])
            sid = scope["id"]
            scope.update(initial)
            scope["active"].update(id=uid(), version=1, digest="original")
            scope["commitments"]["c"].update(id="c", revision=1, status="ACCEPTED", place=scope["destination"])
            scope["fixed"] = {m: scope["options"][m][0]["legs"] for m in ("peer", "third")}
            tx.conn.execute(trips.insert().values(id=tid, state=trip))
            tx.schedule(trip, scope, "solve")
        worker = Worker(store, None, None, simulated=True, model=Observed())
        lease = store.claim("before")
        snapshot, _ = worker.read(lease)
        start = time.monotonic()
        running = asyncio.create_task(worker.external(lease, snapshot, now))
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(0.5)
        pending = not running.done()
        with store.transaction() as tx:
            trip = tx.load(tid)
            update(tx, trip, "third", "withdraw", "c", {}, None)
            tx.save(trip)
        withdrawn_ms = round(1000 * (time.monotonic() - start))
        original = await running
        stale_saved = worker.finish(lease, snapshot, original)
        await worker.once()
        with store.transaction() as tx:
            final = tx.load(tid)["scopes"][sid]
        store.engine.dispose()
    prior, after = original["self"], final["decisions"]["self"]
    return dict(case="withdrawal-race", withdrawal_ms=withdrawn_ms, model_was_pending=pending,
                original_action=prior["action"], stale_saved=stale_saved, after_action=after["action"],
                attempts=prior["attempts"] + after["attempts"], blocked=final["blocked"],
                fixed=len(final["fixed"]), calls_for=sorted(original),
                passed=(pending and not stale_saved and after["status"] != "FALLBACK"
                        and prior["status"] != "FALLBACK" and final["pending"] is None
                        and after["action"] == "ASK_USER" and final["blocked"] == ["self"]))


async def followup(client):
    yield await race(client)
    label, text, expected = EXTRACTION[0]
    result = await interpret(client, text.replace("最晚十一点半到", "最晚上午十一点半到"))
    yield dict(case=label + "-morning", expected=expected, answer=result.value, attempts=result.attempts,
               status=result.status, passed=bool(result.value and result.value["fields"] == expected))


async def run(args):
    if args.provider != "codex":
        raise SystemExit("评测需要指定真实 --provider")
    client = evaluation_client(args.model, args.timeout)
    async def raw():
        for case in CASES:
            yield await probe(client, case)
    direct = args.suite == "raw"
    report = dict(provider=client.provider, model=client.model, reasoning_effort=client.reasoning_effort,
                  started_at=iso(time.time()),
                  suite=digest([PROBE, CASES] if direct else [INSTRUCTION, PROMPT, list(scenarios()), EXTRACTION]),
                  results=[])
    report["experiment"] = args.suite
    stream = raw() if direct else (decisions(client) if args.suite == "decisions" else followup(client))
    async for row in stream:
        print(json.dumps(row, ensure_ascii=False), flush=True)
        report["results"].append(row)
    if args.output:
        # 每次实验输出单独的结果，原始记录不含令牌、模型思考或私有会话。
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf8") as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
            stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    flags(parser)
    parser.add_argument("--suite", choices=["raw", "decisions", "followup"], default="raw")
    parser.add_argument("--output", type=Path)
    asyncio.run(run(parser.parse_args()))
