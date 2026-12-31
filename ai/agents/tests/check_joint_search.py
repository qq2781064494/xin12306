"""python -m tests.check_joint_search：纯内存对照，无模型、外部工具或题库依赖。"""

import json
from statistics import median
from time import perf_counter
from unittest.mock import patch

from travel import negotiation
from travel.common import digest
from .test_joint_search import at, examples, five_members, leg, reference, scope_for


def compare(seed, count):
    names = ("missed", "released_without_solution", "different_best", "different_top_three")
    results = {name: dict.fromkeys(names, 0) for name in ("sample", "solver")}
    feasible = truncated = 0
    for scope in examples(seed=seed, count=count):
        expected = reference(scope)
        feasible += bool(expected)
        # 旧版的 domain 短名单仅用于反事实对照，不影响正式求解器的可行域或排序。
        sample = {m: {p["id"] for p in negotiation.domain(scope, m)} for m in scope["participants"]}
        plans, reason = negotiation.solve(scope)
        truncated += "上限" in reason
        actual = [p["digest"] for p in plans]
        for kind, found in (("sample", reference(scope, sample)), ("solver", actual)):
            stats = results[kind]
            stats["missed"] += bool(expected) and not found
            stats["released_without_solution"] += bool(found) and not expected
            stats["different_best"] += expected[:1] != found[:1]
            stats["different_top_three"] += expected != found
    return dict(seed=seed, count=count, feasible=feasible, truncated=truncated, **results)


def expired_requests():
    # 四人先到，一人晚到。每人 101 条候选，另有过去 25 轮未获答复的陪同请求。
    scope = scope_for({m: [leg(f"G{i}{j:03}", j + (120 if m == "E" else 0)) for j in range(101)]
                       for i, m in enumerate("ABCDE")}, gap=300)
    for limits in scope["mandates"].values():
        limits.update(solo_wait=0, accompanied_wait=300)
    scope["commitments"] = {
        f"{mid}-{i}": {"beneficiary": mid, "provider": peer, "place": scope["destination"],
                       "status": "EXPIRED", "from": at(i), "until": at(i + 10)}
        for i in range(25) for mid, peer in zip("ABCD", "BCDA")
    }
    return scope


def stress(profile):
    scope = expired_requests() if profile == "expired" else five_members(dense=profile in ("dense", "active_tail"))
    if profile == "same_train":
        scope["same_train"] = True
    if profile == "active_tail":
        scope["active"] = dict(paths=[row[-1] for row in scope["options"].values()])
    if profile in ("wide", "no_solo"):
        scope["max_gap"] = 900
        for limits in scope["mandates"].values():
            limits.update(solo_wait=0 if profile == "no_solo" else 900, accompanied_wait=900)

    # 计数与用时分开，避免 mock 的包装开销进入延迟；重复运行必须得到逐项相同的结果。
    with patch.object(negotiation, "evaluate", wraps=negotiation.evaluate) as check:
        baseline = negotiation.solve(scope)
    times = []
    for _ in range(20):
        start = perf_counter()
        result = negotiation.solve(scope)
        times.append((perf_counter() - start) * 1000)
        if result != baseline:
            raise AssertionError("同一候选矩阵产生不同输出")
    plans, reason = baseline
    return dict(profile=profile, plans=len(plans), checks=check.call_count, reason=reason, output=digest(baseline),
                p50_ms=round(median(times), 2), p95_ms=round(sorted(times)[18], 2))


if __name__ == "__main__":
    checks = [compare(20261226, 160), compare(90210, 2000)]
    loads = [stress(name) for name in ("sparse", "dense", "same_train", "wide", "no_solo", "active_tail", "expired")]
    print(json.dumps(dict(comparison=checks, five_members=loads), ensure_ascii=False, indent=2))
    if any(r["truncated"] or any(r["solver"].values()) for r in checks):
        raise SystemExit("独立穷举与实际求解不一致，或发生搜索截断")
    if any(r["reason"] or not r["plans"] or r["checks"] > negotiation.MAX_COMBINATIONS for r in loads):
        raise SystemExit("五人压力样例未通过")
