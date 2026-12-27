"""纯领域求解：以完整路径为选项，保留当前安排、并改以及待履约的分支。"""

from collections import defaultdict
from dataclasses import dataclass

from .common import digest, epoch, iso, on_day

SHARED_LEG = ("train", "run_date", "start", "end", "departure", "arrival", "seat", "price")
DECLINED_REASON = "此版本已被拒绝，等待新的提案"

# 单次 Worker 在短事务内求解。按确定的工作量而非墙钟截断，避免同一输入因机器快慢而漂移。
MAX_COMBINATIONS = 1024
MAX_BRANCHES = 16384
_ZERO = (0, False, 0, 0, 0, 0)


def terms(leg):
    # 观测时间、余票数与票务内部引用不是双方签字的条款。
    return {field: leg[field] for field in SHARED_LEG}


def option(member, legs):
    return {"id": digest([member, list(map(terms, legs))]), "member_id": member, "legs": legs}


def arrival(path):
    return epoch(path["legs"][-1]["arrival"])


def departure(path):
    return epoch(path["legs"][0]["departure"])


def eligible(scope, mandate, legs, fixed, now):
    """已购前缀不能替换；票价、起点、换乘等私人条件始终由本人规则判定。"""
    if not 1 <= len(legs) <= (2 if mandate["transfer"] else 1) or len(legs) < len(fixed):
        return False
    if list(map(terms, legs[:len(fixed)])) != list(map(terms, fixed)):
        return False
    if legs[0]["start"] != mandate["start"] or legs[-1]["end"] != scope["destination"]:
        return False
    if legs[0]["departure"][:10] != scope["date"]:
        return False
    if legs[0]["departure"][11:16] < mandate["earliest"]:
        return False
    latest = min(scope["latest"], mandate["latest"])
    if epoch(legs[-1]["arrival"]) > on_day(scope["date"], latest).timestamp():
        return False
    if mandate["budget"] is not None and sum(leg["price"] for leg in legs) > mandate["budget"]:
        return False
    for i, leg in enumerate(legs):
        dep = epoch(leg["departure"])
        if epoch(leg["arrival"]) <= dep or leg["price"] < 0:
            return False
        if i >= len(fixed) and (leg["seat"] != mandate["seat_type"] or leg["stock"] < 1 or dep <= now):
            return False
        if i and (leg["start"] != legs[i - 1]["end"] or
                  dep - epoch(legs[i - 1]["arrival"]) < mandate["min_transfer"] * 60):
            return False
    return True


def issued_conflict(scope, mid):
    """完整已购行程不依赖库存或未来查询；只复用硬约束判断是否需本人处理。"""
    fixed = scope["fixed"].get(mid, [])
    mandate = scope["mandates"].get(mid)
    return bool(mandate and fixed and fixed[-1]["end"] == scope["destination"]
                and not eligible(scope, mandate, fixed, fixed, 0))


def capacity(paths, fixed):
    # 没有 check_group_capacity 时只能排除已知不可能的组合，不把相交区间的余票简单相加。
    groups = defaultdict(list)
    for path in paths:
        for leg in path["legs"][len(fixed.get(path["member_id"], [])):]:
            groups[leg["train"], leg["run_date"], leg["seat"]].append(leg)
    overlap = False
    for legs in groups.values():
        for leg in legs:
            duplicate = [x for x in legs if (x["start"], x["end"]) == (leg["start"], leg["end"])]
            if len(duplicate) > leg["stock"]:
                return "INSUFFICIENT"
            if sum(epoch(x["departure"]) <= epoch(leg["departure"]) < epoch(x["arrival"]) for x in legs) > 1:
                overlap = True
    return "UNKNOWN" if overlap else "UNVERIFIED"


def valid_promise(c, provider, member, place, begin, end):
    return (c["provider"] == provider and c["beneficiary"] == member and c["place"] == place
            and epoch(c["from"]) <= begin and epoch(c["until"]) >= end and c["status"] == "ACCEPTED")


def _companion(scope, mid, start, last, times, *, option_id=None):
    """先找已承诺者，再找可询问者；多份有效承诺按成员而非消息到达顺序选择。"""
    others = sorted(m for m in times if m != mid and times[m] <= start)
    place = scope["destination"]
    promises = scope["commitments"].values()
    consent = next((m for m in others if any(valid_promise(c, m, mid, place, start, last)
                                              for c in promises)), None)
    if consent:
        return consent, True
    # 已拒绝或已撤回的相同请求不能由自动协商再次发给原承担人。
    refused = {c["provider"] for c in promises if
               c["beneficiary"] == mid and c["status"] in ("DECLINED", "WITHDRAWN", "EXPIRED")
               and c["place"] == place and epoch(c["from"]) <= start and epoch(c["until"]) >= last}
    # 搜索剪枝只看是否可能找到人；完整路径、本人选项和等待区间全部确定后才采用本轮请求。
    if option_id and scope.get("revision") is not None and scope.get("decision_revision") == scope["revision"]:
        advice = scope.get("decisions", {}).get(mid, {})
        requested = advice.get("requested_provider")
        if (advice.get("action") == "ASK_COMMITMENT" and advice.get("status") in ("MODEL", "CORRECTED")
                and advice.get("option") == option_id and requested in others and requested not in refused
                and advice.get("wait_from") == iso(start) and advice.get("wait_until") == iso(last)):
            return requested, False
    return next((m for m in others if m not in refused), None), False


def evaluate(scope, paths):
    """同一规则同时校验草案、原版可执行性与最后一次切换。"""
    times = {p["member_id"]: arrival(p) for p in paths}
    last = max(times.values())
    gap = (last - min(times.values()) + 59) // 60
    if gap > scope["max_gap"]:
        return None, f"到站相差 {gap} 分钟，超出 {gap - scope['max_gap']} 分钟"
    if scope["same_train"]:
        # 同一终点的末段仍须存在实际共同乘车区间，不能只比较车次文本。
        legs = [p["legs"][-1] for p in paths]
        if (len({(l["train"], l["run_date"], l["end"]) for l in legs}) != 1 or
                max(epoch(l["departure"]) for l in legs) >= min(times.values())):
            return None, "未找到同一运行日且有共同区间的列车"
    cap = capacity(paths, scope["fixed"])
    if cap == "INSUFFICIENT":
        return None, "相同区间的剩余座位少于未购人数"
    conditions = []
    for path in sorted(paths, key=lambda p: p["member_id"]):
        mid = path["member_id"]
        start = times[mid]
        mandate = scope["mandates"][mid]
        if last - start <= mandate["solo_wait"] * 60:
            continue
        if last - start > mandate["accompanied_wait"] * 60:
            return None, "会合时间不满足成员条件"
        provider, accepted = _companion(scope, mid, start, last, times, option_id=path.get("id"))
        if not provider:
            return None, "缺少有效会合承诺，请调整个人条件或更换车次"
        conditions.append(dict(beneficiary=mid, provider=provider, place=scope["destination"],
                               until=iso(last), **{"from": iso(start)}, accepted=accepted))
    return dict(paths=paths, conditions=conditions, gap=gap, capacity=cap), ""


def domain(scope, mid, *, full=False):
    candidates = scope["options"].get(mid, [])
    # 对外保留短预览；预览不是求解域。已购前缀以签字条款为准，当前版本不能补回已失效的候选。
    if full:
        fixed = list(map(terms, scope["fixed"].get(mid, [])))
        return list({p["id"]: p for p in candidates if p["member_id"] == mid
                     and list(map(terms, p["legs"][:len(fixed)])) == fixed}.values())
    active = current(scope, mid)
    chosen = scope["choices"].get(mid) or scope.get("counters", {}).get(mid) or (
        scope.get("decisions", {}).get(mid, {}).get("option"))
    # 优先显式改约；用首、中、尾保留不同到达时间段。已生效版本单独占一个位置。
    items = {p["id"]: p for p in candidates}
    keep = items.pop(active["id"], None) if active else None
    picked = [items.pop(chosen)] if chosen in items else []
    # 优先保留本人按偏好排首位的选项，其余名额覆盖不同时窗。
    if items and not picked:
        picked.append(items.pop(next(iter(items))))
    pool = sorted(items.values(), key=lambda p: (arrival(p), p["id"]))
    count = min(len(pool), 3 - len(picked))
    picked.extend(pool[round((i + 1) * len(pool) / count) - 1] for i in range(count))
    return picked + ([keep] if keep else [])


def current(scope, mid):
    plan = scope["active"]
    return next((p for p in plan["paths"] if p["member_id"] == mid), None) if plan else None


def fingerprint(plan):
    body = [[p["member_id"], p["id"]] for p in plan["paths"]]
    return digest([body, plan["conditions"]])


@dataclass(frozen=True)
class _Route:
    path: dict
    at: int
    depart: int
    limit: int
    demand: tuple
    cost: tuple


def _rows(scope, mid):
    if not scope["options"].get(mid):
        return
    active = (current(scope, mid) or {}).get("id")
    preferred = scope.get("decisions", {}).get(mid, {}).get("option")
    paid = len(scope["fixed"].get(mid, []))
    mandate = scope["mandates"][mid]
    wait = min(scope["max_gap"], max(mandate["solo_wait"], mandate["accompanied_wait"]))
    for rank, path in enumerate(domain(scope, mid, full=True)):
        ref, at = path["id"], arrival(path)
        # 分别对应未采纳的本人提案、待承诺、修改、模型建议、最差名次和跨度。
        cost = (ref != scope["choices"].get(mid, ref), False, ref != active, -int(ref == preferred), rank, 0)
        demand = tuple(((l["train"], l["run_date"], l["seat"], l["start"], l["end"]), l["stock"])
                       for l in path["legs"][paid:])
        yield _Route(path, at, epoch(path["legs"][-1]["departure"]), at + wait * 60, demand, cost)


def _windows(scope, rows):
    """按最晚到站时刻和同车实例分桶。并列最晚时仅最小成员号作锚点，每个组合恰好归一桶。"""
    groups = defaultdict(lambda: defaultdict(list))
    for mid, routes in rows.items():
        for route in routes:
            leg = route.path["legs"][-1]
            key = (leg["train"], leg["run_date"], leg["end"]) if scope["same_train"] else None
            groups[key][mid].append(route)
    for group in groups.values():
        if len(group) != len(rows):
            continue
        anchors = {(r.at, m) for m, routes in group.items() for r in routes}
        for last, owner in sorted(anchors):
            pools = {}
            for mid, routes in group.items():
                if mid == owner:
                    pool = [r for r in routes if r.at == last]
                else:
                    pool = [r for r in routes if r.at <= last <= r.limit and (r.at < last or owner < mid)]
                if not pool:
                    break
                pools[mid] = pool
            else:
                yield last, pools


def _merge(a, b):
    # 对每一维都单调。用后缀的逐维最优值估计下界，不能假定各维的最优来自同一条路径。
    return (a[0] + b[0], a[1] or b[1], a[2] + b[2], a[3] + b[3], max(a[4], b[4]), max(a[5], b[5]))


def _first_span(scope, last, pools):
    # 首到者若不能独等，必须至少还有一名不同成员同时到。相同成员的两条平行候选不算陪同。
    limit = min(max(r.at for r in routes) for routes in pools.values())
    floor, ceiling, rank, seen = last, None, float("inf"), {}
    for mid, routes in pools.items():
        solo = scope["mandates"][mid]["solo_wait"] * 60
        for route in routes:
            if route.at <= limit and (last - route.at <= solo or seen.setdefault(route.at, mid) != mid):
                if route.at < floor:
                    floor = route.at
                if ceiling is None or route.at > ceiling:
                    ceiling = route.at
                # 任一组合至少选一条满足首到条件的路径。并列首到时，第二个不同成员必会计入。
                if route.cost[4] < rank:
                    rank = route.cost[4]
    return floor, ceiling, rank


def _prioritized(scope, rows):
    # 仅预存窗口的下界与原路径引用，不为每次入窗复制评分、生成摘要或检查全部承诺。
    for last, pools in _windows(scope, rows):
        floor, ceiling, rank = _first_span(scope, last, pools)
        if ceiling is None:
            continue
        bound = (*_ZERO[:4], rank, (last - ceiling + 59) // 60)
        for mid, routes in pools.items():
            row = [r for r in routes if r.at >= floor]
            if not row:
                break
            pools[mid] = row
            # 忽略潜在承诺冲突。若连最晚可选班次也要有人陪且没有承诺，则一定至少待一项答复。
            solo = scope["mandates"][mid]["solo_wait"] * 60
            pending = not scope["commitments"] and all(last - r.at > solo for r in row)
            minima = tuple(map(min, zip(*(r.cost for r in row))))
            bound = _merge(bound, (minima[0], pending, *minima[2:]))
        else:
            yield bound, last, pools


def _order(scope, last, pools):
    earliest = {m: min(r.at for r in routes) for m, routes in pools.items()}
    ordered = []
    for mid, routes in pools.items():
        solo = scope["mandates"][mid]["solo_wait"] * 60
        row = []
        for route in routes:
            wait = last - route.at
            accepted = True
            if wait > solo:
                # 用所有人最早可到时刻作乐观判断。可能有人陪不代表已承诺，完整组合仍由 evaluate 复核。
                provider, accepted = _companion(scope, mid, route.at, last, earliest)
                if not provider:
                    continue
            cost = route.cost
            row.append(((cost[0], not accepted, *cost[2:5], (wait + 59) // 60), route))
        if not row:
            return []
        row.sort(key=lambda item: item[0])
        ordered.append((mid, row))
    return sorted(ordered, key=lambda item: len(item[1]))


def solve(scope):
    """只组合经过 reconcile 私人复核的路径；截断只限制搜索量，绝不跳过完整校验。"""
    members = sorted(scope["participants"])
    if not 2 <= len(members) <= 5:
        return [], "等待其他成员加入或补充候选"
    if any(issued_conflict(scope, m) for m in members):
        # 完整已购事实无法由候选替换；公共原因不披露私人的预算或具体时间限制。
        return [], "已有行程与当前条件冲突，等待相关成员处理"
    rows = {m: list(_rows(scope, m)) for m in members}
    if not all(rows.values()):
        return [], "等待其他成员加入或补充候选"
    selected, best, exclusions = {}, [], {}
    branches = checked = 0
    truncated = False

    def visit(index, score, demand, first, depart, alone):
        nonlocal branches, checked, truncated
        if index == len(order):
            if checked >= MAX_COMBINATIONS:
                truncated = True
                return
            checked += 1
            # 即使按最窄域先搜索，签字内容和稳定摘要也必须按成员号生成。
            paths = [selected[m] for m in members]
            plan, _ = evaluate(scope, paths)
            if not plan:
                return
            key = fingerprint(plan)
            if key in scope.get("declined_plans", {}):
                exclusions[DECLINED_REASON] = min(score[0], exclusions.get(DECLINED_REASON, len(members)))
                return
            if key in scope.get("unavailable_plans", {}):
                reason = "组合余票不足，等待库存复查"
                exclusions[reason] = min(score[0], exclusions.get(reason, len(members)))
                return
            plan.update(digest=key, changed=[m for m in members
                        if selected[m]["id"] != (current(scope, m) or {}).get("id")])
            conditional = any(not c["accepted"] for c in plan["conditions"])
            best.append(((score[0], conditional, *score[2:], key), plan))
            best.sort(key=lambda item: item[0])
            del best[3:]
            return
        mid, row = order[index]
        for cost, route in row:
            lower = _merge(score, cost)
            # 严格差于第三名才剪枝；平分时仍需用真正的方案摘要决定顺序。
            if len(best) == 3 and _merge(lower, suffix[index + 1]) > best[-1][0][:-1]:
                continue
            if branches >= MAX_BRANCHES:
                truncated = True
                return
            branches += 1
            begin, end = max(depart, route.depart), min(first, route.at)
            if scope["same_train"] and begin >= end:
                continue
            # 第一人必须有人陪时，只有所有未选成员都不可能及时到达才剪枝。不能对半个方案直接 evaluate。
            if route.at < first:
                needs_peer = last - route.at > scope["mandates"][mid]["solo_wait"] * 60
            else:
                needs_peer = alone and route.at > first
            if needs_peer and earliest[index + 1] > end:
                continue
            # 同一区间按所有未购者观测的最小余票剪枝；不同区间的相交留给票务核验。
            counts = demand.copy()
            for key, stock in route.demand:
                n, limit = counts.get(key, (0, stock))
                if n + 1 > min(limit, stock):
                    break
                counts[key] = (n + 1, min(limit, stock))
            else:
                selected[mid] = route.path
                visit(index + 1, lower, counts, end, begin, needs_peer)
                if truncated:
                    return

    # 全部窗口先比较排序下界。足够好的已有结果能跳过整个时间窗；避免按时刻先后偏向早班车。
    for bound, last, pools in sorted(_prioritized(scope, rows), key=lambda item: item[0]):
        if len(best) == 3 and bound > best[-1][0][:-1]:
            break
        order = _order(scope, last, pools)
        if not order:
            continue
        suffix = [_ZERO] * (len(order) + 1)
        earliest = [float("inf")] * (len(order) + 1)
        for i in reversed(range(len(order))):
            minima = tuple(map(min, zip(*(cost for cost, _ in order[i][1]))))
            suffix[i] = _merge(minima, suffix[i + 1])
            earliest[i] = min(earliest[i + 1], min(r.at for _, r in order[i][1]))
        if len(best) < 3 or suffix[0] <= best[-1][0][:-1]:
            # 最差名次和跨度按 max 合并，故可以提前带入窗口下界而不会重复计分。
            visit(0, (*_ZERO[:4], *bound[4:]), {}, last, float("-inf"), False)
        if truncated:
            break

    plans = [plan for _, plan in best]
    if truncated:
        return plans, "组合搜索达到上限，仅展示已核验范围内的结果"
    if not plans or best[0][0][0]:
        # 提案可能在到站分桶前已被剪掉。按其完整路径解释冲突，不能用半个组合推断最终跨度。
        preferred = [min(row, key=lambda r: r.cost) for row in rows.values()]
        missed = sum(r.cost[0] for r in preferred)
        if exclusions and (not plans or min(exclusions.values()) < best[0][0][0]):
            # 另有未遭拒绝、仅暂时缺票的方案时，仍需允许后续复查。
            if not plans and len(exclusions) > 1:
                del exclusions[DECLINED_REASON]
            return plans, min(exclusions, key=exclusions.get)
        if not plans or missed < best[0][0][0]:
            _, reason = evaluate(scope, [r.path for r in preferred])
            return plans, reason or "当前已查范围内没有可行组合"
    return plans, ""
