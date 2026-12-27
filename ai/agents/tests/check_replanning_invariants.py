"""python -m tests.check_replanning_invariants：在 R 开发/测试脚本的同一事实截面复核增量结果。"""

import argparse
import asyncio
import json
from collections import Counter
from copy import copy, deepcopy
from datetime import datetime, timedelta
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark.runtime import _Replay
from benchmark.audit import workflow_hash
from travel.common import digest
from tests.test_joint_search import reference


CASES = Path(__file__).resolve().parents[1] / "benchmark/cases/replanning.json"
TERMS = ("train", "run_date", "start", "end", "departure", "arrival", "seat", "price")
PROMISE = ("provider", "beneficiary", "place", "from", "until")


def cases():
    # 冻结公开前缀为 8 道开发和 12 道测试。逐个对象解码后停止，不装载后面的留出题。
    decoder = json.JSONDecoder()
    with CASES.open(encoding="utf-8") as stream:
        if next(stream).strip() != "[":
            raise ValueError("题库布局变化，请先复查公开划分")
        for number in range(1, 21):
            raw = ""
            for line in stream:
                raw += line
                try:
                    row, end = decoder.raw_decode(raw.lstrip())
                except json.JSONDecodeError:
                    continue
                if (raw.lstrip()[end:].strip() != "," or row["id"] != f"R{number:03}"
                        or row["split"] != ("dev" if number <= 8 else "test")):
                    raise ValueError("公开题号或数据划分变化")
                yield row
                break
            else:
                raise ValueError("公开数据不完整")


def terms(legs):
    # 已出票证明只看不可变票项。票务侧剩余库存不是已经买到的票的一部分。
    return [{k: leg[k] for k in TERMS} for leg in legs]


def moment(value):
    return datetime.fromisoformat(value)


def _issued(runner, scope, event):
    """直接从外部事实和注入指令建已购账本，不读取运行器处理后的 fixed 或候选。"""
    kind, actor, *parts = event
    mid, day = runner.ids[actor], scope["date"]
    start = scope["mandates"][mid]["start"]
    if kind == "fixed":
        matrix = runner.routes[mid, day, start, scope["destination"]]
        return mid, terms(matrix[:1])
    origin, train, dep, arr, run_date = parts
    return mid, [dict(train=train, run_date=run_date, start=origin, end=start, seat="2", price=10000,
                      departure=f"{day}T{dep}:00+08:00", arrival=f"{day}T{arr}:00+08:00")]


class Probe(_Replay):
    """两边只替换为相同的本地票务矩阵；真实 Worker 与独立重读使用分开的查询账本。"""

    def __init__(self, folder, payload):
        super().__init__(folder, payload)
        self.queries = []

    async def search(self, token, **args):
        self.queries.append((token, args["date"], args["start"], args["end"], args["seat_type"]))
        return await super().search(token, **args)

    def snapshot(self):
        with self.store.transaction() as tx:
            return tx.load(self.tid)


def _cutoff(scope, mandate):
    return moment(scope["date"] + "T" + min(mandate["latest"], scope["latest"]) + ":00+08:00")


def legal(scope, mandate, legs, issued, now):
    """独立校验完整票价、私人时窗、本人席别和换乘连接，不调用线上 eligible 或排序器。"""
    if (not legs or len(legs) > (2 if mandate["transfer"] else 1)
            or legs[0]["start"] != mandate["start"] or legs[-1]["end"] != scope["destination"]
            or legs[0]["departure"][:10] != scope["date"] or legs[0]["departure"][11:16] < mandate["earliest"]
            or moment(legs[-1]["arrival"]) > _cutoff(scope, mandate)
            or terms(legs[:len(issued)]) != issued):
        return False
    if mandate["budget"] is not None and sum(leg["price"] for leg in legs) > mandate["budget"]:
        return False
    for i, leg in enumerate(legs):
        depart = moment(leg["departure"])
        if leg["price"] < 0 or moment(leg["arrival"]) <= depart:
            return False
        if i >= len(issued) and (leg["seat"] != mandate["seat_type"] or leg["stock"] <= 0 or depart.timestamp() <= now):
            return False
        if i and (legs[i - 1]["end"] != leg["start"] or
                  depart - moment(legs[i - 1]["arrival"]) < timedelta(minutes=mandate["min_transfer"])):
            return False
    return True


async def full(runner, scope, issued):
    """在当前模拟时刻独立重读所有未购后缀，不运行第二套业务系统，不从增量候选反推可行性。"""
    view = copy(runner)
    view.routes, view.reads, view.queries = deepcopy(runner.routes), [], []
    members = sorted(scope["participants"])
    # 已知一人不可能在截止前换乘时，不把全员无效查票算作节省。
    for mid in members:
        fixed, own = issued.get(mid, []), scope["mandates"][mid]
        if fixed and fixed[-1]["end"] != scope["destination"]:
            ready = moment(fixed[-1]["arrival"]) + timedelta(minutes=own["min_transfer"])
            if ready >= _cutoff(scope, own):
                return set(), [], "TRANSFER_CUTOFF"
    domains = []
    for mid in members:
        fixed, own = issued.get(mid, []), scope["mandates"][mid]
        start = fixed[-1]["end"] if fixed else own["start"]
        suffixes = [[]]
        if not fixed or start != scope["destination"]:
            result = await view.search(mid, date=scope["date"], start=start, end=scope["destination"],
                                       seat_type=own["seat_type"], transfer=own["transfer"] and not fixed)
            if result["truncated"] or result["coverage"] != "SIMULATED":
                raise ValueError("缺少完整票务矩阵，不能推断不可行")
            suffixes = [p["legs"] for p in result["options"]]
        paths = []
        for tail in suffixes:
            legs = fixed + tail
            if legal(scope, own, legs, fixed, view.now):
                paths.append(dict(member_id=mid, legs=legs, id=digest([mid, terms(legs)])))
        domains.append(paths)
    # 复用测试侧独立穷举器。每次只传一个组合，绕开其 top-3 裁剪；不要求两边排序或首选相同。
    facts = {k: scope[k] for k in ("mandates", "participants", "same_train", "max_gap", "destination", "commitments")}
    feasible = set()
    for group in product(*domains):
        fresh = {p["member_id"]: [p] for p in group}
        feasible.update(reference(dict(facts, options=fresh, fixed=issued, choices={}, decisions={}, active=None)))
    return feasible, view.queries, None


def _matches(plan, feasible):
    # 重新从实际路径、票项、承诺计算签约内容；不能只相信被测程序保存的摘要和 gap。
    paths = sorted(plan["paths"], key=lambda p: p["member_id"])
    body = [[p["member_id"], digest([p["member_id"], terms(p["legs"])])] for p in paths]
    key = digest([body, plan["conditions"]])
    if key not in feasible or key != plan["digest"] or any(p["id"] != pair[1] for p, pair in zip(paths, body)):
        return False
    times = [moment(p["legs"][-1]["arrival"]) for p in paths]
    return plan["gap"] == (int((max(times) - min(times)).total_seconds()) + 59) // 60


def compare(scope, feasible):
    """区分无解、待答复、待确认和继续执行；已暂停的旧版不是可执行结果。"""
    selected = scope["pending"] or (scope["active"] if not scope["blocked"] else None)
    asks = [c for c in scope["commitments"].values() if c["status"] == "PENDING"]
    issues = []
    if any(not _matches(p, feasible) for p in scope["alternatives"]):
        issues.append("INVALID_ALTERNATIVE")
    if selected:
        state = "DRAFT" if scope["pending"] else "ACTIVE"
        if not _matches(selected, feasible):
            issues.append("INVALID_SELECTED")
        if asks or any(not c["accepted"] for c in selected["conditions"]):
            issues.append("UNCONFIRMED_COMPANION")
        if state == "ACTIVE" and set(selected["confirmed"]) != set(scope["participants"]):
            issues.append("UNSIGNED_ACTIVE")
    elif asks:
        state = "WAITING_CONSENT"
        best = next(iter(scope["alternatives"]), None)
        needed = [c for c in best["conditions"] if not c["accepted"]] if best else []
        def requests(items):
            return Counter(tuple(c[k] for k in PROMISE) for c in items)
        if not needed or requests(asks) != requests(needed):
            issues.append("UNSUPPORTED_REQUEST")
    else:
        state = "NO_SOLUTION"
        if feasible:
            issues.append("MISSED_REPAIR")
    return state, issues


def _gate(trip, scope):
    for mid in scope["participants"]:
        if mid not in scope["mandates"]:
            return "NO_MANDATE"
        if trip["members"][mid]["status"] != "ACTIVE" or not scope["mandates"][mid]["share"]:
            return "NO_SHARING"
    return None


def _preserved(scope, issued):
    if not issued and not scope["fixed"]:
        return None
    if {m: terms(legs) for m, legs in scope["fixed"].items()} != issued:
        return False
    # 可行方案没有保留票段和存储层丢失票段是两种不同故障；均计入已购事实检查。
    for plan in (scope["active"], scope["pending"], *scope["alternatives"]):
        if plan:
            paths = {p["member_id"]: p["legs"] for p in plan["paths"]}
            if any(terms(paths.get(mid, [])[:len(fixed)]) != fixed for mid, fixed in issued.items()):
                return False
    return True


def _path_changes(previous, scope):
    # 只有变更前后各有完整可比较的条款时，才按路径和参与者差集计算变更人数。
    old = previous["pending"] or previous["active"]
    new = scope["pending"] or (scope["active"] if not scope["blocked"] else None)
    if not old or not new:
        return None
    a, b = ({p["member_id"]: terms(p["legs"]) for p in plan["paths"]} for plan in (old, new))
    return {m for m in a.keys() | b.keys() if a.get(m) != b.get(m)}


async def inspect(runner, before, issued, actual, triggers):
    trip = runner.snapshot()
    scope = trip["scopes"][runner.sid]
    prior = before["scopes"][runner.sid]
    def alias(mid):
        return trip["members"][mid]["alias"]

    failures = []
    others = {k: v for k, v in before["scopes"].items() if k != runner.sid}
    if any(other != trip["scopes"].get(k) for k, other in others.items()):
        failures.append("OTHER_SCOPE_CHANGED")
    if scope["pending"] and scope["pending"]["id"] != (prior["pending"] or {}).get("id") and scope["pending"]["confirmed"]:
        failures.append("REUSED_SIGNATURE")
    fixed_ok = _preserved(scope, issued)
    if fixed_ok is False:
        failures.append("ISSUED_FACT_CHANGED")
    gate = _gate(trip, scope)
    if gate:
        state, queries, skipped, feasible = "GATED", [], gate, None
        if scope["pending"] or scope["alternatives"] or scope["active"] and not scope["blocked"]:
            failures.append("UNAUTHORIZED_PLAN")
    else:
        feasible, queries, skipped = await full(runner, scope, issued)
        state, issues = compare(scope, feasible)
        failures.extend(issues)
        if Counter(actual) - Counter(queries):
            failures.append("UNNECESSARY_QUERY")
    # 只统计这次排空即时队列的增量读取；不假定声明的 recheck 等价于已调用票务。
    touched = {alias(mid) for mid, *_ in actual}
    if touched - {actor for action, actor in triggers if action in ("mandate", "periodic")}:
        failures.append("UNRELATED_MEMBER_QUERY")
    changed = _path_changes(prior, scope)
    return dict(state=state, failures=failures, skipped=skipped,
                feasible=len(feasible) if feasible is not None else None,
                fixed_legs=sum(map(len, issued.values())), fixed_ok=fixed_ok,
                other_scopes=len(others), changed=sorted(map(alias, changed)) if changed is not None else None,
                blocked=sorted(map(alias, scope["blocked"])),
                participants=len(scope["participants"]), touched=sorted(touched),
                recheck=sorted(map(alias, scope["impact"].get("recheck", []))),
                confirm=sorted(map(alias, scope["impact"].get("confirm", []))),
                incremental=len(actual), full=len(queries) if not skipped else None)


def _trigger(event):
    if event[0] in ("mandate", "choose", "periodic", "answer", "refuse", "withdraw"):
        return event[0], event[1]
    if event[0] == "api" and event[2] in ("mandate", "join", "leave"):
        return event[2], event[1]
    return None


async def replay(row):
    data, checkpoints, warmup = row["input"], [], Counter()
    with TemporaryDirectory(prefix="trip-invariants-") as folder:
        run = Probe(folder, data)
        try:
            run.seed(data)
            issued, triggers = {}, []
            for i, event in enumerate(data["events"]):
                if event[0] in ("fixed", "prefix"):
                    mid, ticket = _issued(run, run.snapshot()["scopes"][run.sid], event)
                    issued.setdefault(run.sid, {})[mid] = ticket
                if trigger := _trigger(event):
                    if not triggers:
                        before = run.snapshot()
                    triggers.append(trigger)
                start = len(run.queries)
                await run.step(event)
                if event[0] != "run":
                    continue
                if not triggers:
                    warmup["initial_or_verification"] += 1
                    continue
                result = await inspect(run, before, issued.get(run.sid, {}), run.queries[start:], triggers)
                checkpoints.append(dict(id=row["id"], split=row["split"], event_index=i, **result))
                triggers.clear()
            if not checkpoints or triggers:
                raise ValueError(f"{row['id']} 没有覆盖全部重规划事件")
        finally:
            run.store.engine.dispose()
    return checkpoints, warmup


def summary(rows):
    hard = [r for r in rows if r["feasible"] is not None]
    gated = [r for r in rows if r["feasible"] is None]
    paired = [r for r in rows if r["full"] is not None]
    fixed = [r for r in rows if r["fixed_legs"]]
    comparable = [r for r in rows if r["changed"] is not None]
    full_reads = sum(r["full"] for r in paired)
    local_reads = sum(r["incremental"] for r in paired)
    return dict(cases=len({r["id"] for r in rows}), checkpoints=len(rows),
                hard_checked=len(hard), hard_passed=sum(not r["failures"] for r in hard),
                gates_checked=len(gated), gates_passed=sum(not r["failures"] for r in gated),
                other_scopes_checked=sum(r["other_scopes"] for r in rows),
                states=dict(Counter(r["state"] for r in rows)),
                fixed_checked=len(fixed), fixed_passed=sum(r["fixed_ok"] for r in fixed),
                fixed_leg_observations=sum(r["fixed_legs"] for r in fixed),
                query_pairs=len(paired), skipped_query_pairs=dict(Counter(r["skipped"] for r in rows if r["skipped"])),
                full_reads=full_reads, incremental_reads=local_reads, fewer_reads=full_reads - local_reads,
                unpaired_reads=sum(r["incremental"] for r in rows if r["skipped"]),
                participant_visits=sum(r["participants"] for r in rows),
                comparable_paths=len(comparable), path_changes=sum(len(r["changed"]) for r in comparable),
                queried_visits=sum(len(r["touched"]) for r in rows),
                blocked_visits=sum(len(r["blocked"]) for r in rows),
                recheck_visits=sum(len(r["recheck"]) for r in rows),
                confirmation_visits=sum(len(r["confirm"]) for r in rows),
                failures=[(r["id"], r["event_index"], r["failures"]) for r in rows if r["failures"]])


async def main(output=None):
    rows, excluded = [], Counter()
    for row in cases():
        checked, warmup = await replay(row)
        rows.extend(checked)
        excluded.update(warmup)
    stats = summary(rows)
    report = dict(mode="SIMULATED", model_calls=0, mcp_calls=0, workflow_hash=workflow_hash(),
                  total=stats, excluded=excluded,
                  by_split={s: summary([r for r in rows if r["split"] == s]) for s in ("dev", "test")},
                  observations=rows)
    if output:
        # 独立落盘全部观察点，已有实验拒绝覆盖；失败轨迹也保留以供修复后回放。
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        print(json.dumps(dict(output=str(path), total=stats), ensure_ascii=False))
    else:
        print(json.dumps(report, ensure_ascii=False))
    if stats["failures"] or not all(stats[k] for k in ("hard_checked", "fixed_checked", "query_pairs")):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="独立结果 JSON，拒绝覆盖已有文件")
    asyncio.run(main(parser.parse_args().output))
