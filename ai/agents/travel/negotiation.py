"""纯领域求解：以完整路径为选项，保留当前安排、并改以及待履约的分支。"""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, namedtuple
from functools import cache
from heapq import heapify, heappop, heappush
from itertools import pairwise
from math import inf
from operator import attrgetter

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
    if fixed and list(map(terms, legs[:len(fixed)])) != list(map(terms, fixed)):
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
        if len(legs) == 1 and legs[0]["stock"] >= 1:
            continue
        counts = Counter((l["start"], l["end"]) for l in legs)
        if any(counts[l["start"], l["end"]] > l["stock"] for l in legs):
            return "INSUFFICIENT"
        # 区间按出发时刻排序，若存在重叠，必有相邻两段重叠。首尾相接仍可复用座位。
        spans = [(epoch(l["departure"]), epoch(l["arrival"])) for l in legs]
        ordered = sorted((a, b) for a, b in spans if a < b)
        overlap |= any(end > start for (_, end), (start, _) in pairwise(ordered))
    return "UNKNOWN" if overlap else "UNVERIFIED"


def valid_promise(c, provider, member, place, begin, end):
    return (c["provider"] == provider and c["beneficiary"] == member and c["place"] == place
            and epoch(c["from"]) <= begin and epoch(c["until"]) >= end and c["status"] == "ACCEPTED")


def _coverage(scope):
    # 仅在本次求解内复用。承诺必须由同一人、同一条记录覆盖全程，不能把两段承诺拼起来。
    intervals = defaultdict(list)
    for c in scope["commitments"].values():
        if c["place"] == scope["destination"] and c["status"] in ("ACCEPTED", "DECLINED", "WITHDRAWN", "EXPIRED"):
            key = (c["beneficiary"], c["provider"], c["status"] == "ACCEPTED")
            intervals[key].append((epoch(c["from"]), epoch(c["until"])))

    @cache
    def until(mid, provider, accepted, start):
        spans = intervals.get((mid, provider, accepted), ())
        return max((end for begin, end in spans if begin <= start), default=-inf)

    return until


def _companion(scope, mid, start, last, times, until, *, option_id=None):
    """先找已承诺者，再找可询问者；多份有效承诺按成员而非消息到达顺序选择。"""
    others = sorted(m for m in times if m != mid and times[m] <= start)
    consent = next((m for m in others if until(mid, m, True, start) >= last), None)
    if consent:
        return consent, True
    # 已拒绝或已撤回的相同请求不能由自动协商再次发给原承担人。
    available = [m for m in others if until(mid, m, False, start) < last]
    # 搜索剪枝只看是否可能找到人；完整路径、本人选项和等待区间全部确定后才采用本轮请求。
    if option_id and scope.get("revision") is not None and scope.get("decision_revision") == scope["revision"]:
        advice = scope.get("decisions", {}).get(mid, {})
        requested = advice.get("requested_provider")
        if (advice.get("action") == "ASK_COMMITMENT" and advice.get("status") in ("MODEL", "CORRECTED")
                and advice.get("option") == option_id and requested in available
                and advice.get("wait_from") == iso(start) and advice.get("wait_until") == iso(last)):
            return requested, False
    return (available[0] if available else None), False


def evaluate(scope, paths, *, until=None):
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
        # 独立复核总是读取本次 scope，不能沿用上轮撤回前的索引。
        until = until or _coverage(scope)
        provider, accepted = _companion(scope, mid, start, last, times, until, option_id=path.get("id"))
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
                     and (not fixed or list(map(terms, p["legs"][:len(fixed)])) == fixed)}.values())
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


_Route = namedtuple("_Route", "path at depart demand cost")
_at = attrgetter("at")


def _rows(scope, mid):
    if not scope["options"].get(mid):
        return
    active = (current(scope, mid) or {}).get("id")
    preferred = scope.get("decisions", {}).get(mid, {}).get("option")
    paid = len(scope["fixed"].get(mid, []))
    for rank, path in enumerate(domain(scope, mid, full=True)):
        ref, at = path["id"], arrival(path)
        # 分别对应未采纳的本人提案、待承诺、修改、模型建议、最差名次和跨度。
        cost = (ref != scope["choices"].get(mid, ref), False, ref != active, -int(ref == preferred), rank, 0)
        demand = tuple(((l["train"], l["run_date"], l["seat"], l["start"], l["end"]), l["stock"])
                       for l in path["legs"][paid:])
        yield _Route(path, at, epoch(path["legs"][-1]["departure"]), demand, cost)


def _windows(scope, rows):
    """按最晚到站时刻和同车实例分桶。并列最晚时仅最小成员号作锚点，每个组合恰好归一桶。"""
    groups = defaultdict(lambda: defaultdict(list))
    waits = {}
    for mid, routes in rows.items():
        mandate = scope["mandates"][mid]
        waits[mid] = min(scope["max_gap"], max(mandate["solo_wait"], mandate["accompanied_wait"])) * 60
        for route in routes:
            leg = route.path["legs"][-1]
            key = (leg["train"], leg["run_date"], leg["end"]) if scope["same_train"] else None
            groups[key][mid].append(route)
    for group in groups.values():
        if len(group) != len(rows):
            continue
        # 按到达时刻二分取窗；个人名次已保存在 cost 里，搜索顺序仍由完整评分决定。
        for routes in group.values():
            routes.sort(key=_at)
        anchors = {(r.at, m) for m, routes in group.items() for r in routes}
        for last, owner in sorted(anchors):
            pools = {}
            for mid, routes in group.items():
                start = bisect_left(routes, last if mid == owner else last - waits[mid], key=_at)
                stop = (bisect_left if mid < owner else bisect_right)(routes, last, key=_at)
                if start >= stop:
                    break
                pools[mid] = routes[start:stop]
            else:
                yield last, pools, min(r.cost[4] for r in pools[owner])


def _minima(costs):
    # 逐维最优值可来自不同路径；不能直接取字典序最小的一条代替下界。
    return tuple(map(min, zip(*costs)))


def _merge(a, b):
    return (a[0] + b[0], a[1] or b[1], a[2] + b[2], a[3] + b[3], max(a[4], b[4]), max(a[5], b[5]))


def _first_choices(last, pools, solo):
    # 首到者若不能独等，必须至少还有一名不同成员同时到。相同成员的两条平行候选不算陪同。
    limit = min(routes[-1].at for routes in pools.values())
    seen = {}
    for mid, routes in pools.items():
        for route in routes:
            if route.at > limit:
                break
            if last - route.at <= solo[mid] or seen.setdefault(route.at, mid) != mid:
                yield route.at, route.cost[4]


def _prioritized(scope, rows, until, best):
    # 先按全局最低代价和锚点名次排队，只给还有机会进前三的窗口扫描首到者、精算下界。
    base = _ZERO
    for routes in rows.values():
        base = _merge(base, _minima(r.cost for r in routes))
    solo = {m: scope["mandates"][m]["solo_wait"] * 60 for m in rows}
    latest = {m: max((until(m, peer, True, inf) for peer in rows if peer != m), default=-inf) for m in rows}
    queue = []
    for seq, (last, pools, rank) in enumerate(_windows(scope, rows)):
        # 连最晚班次也不能独等，且没有承诺覆盖至会合时刻，则此窗必需额外答复。
        pending = any(last > latest[m] and last - row[-1].at > solo[m] for m, row in pools.items())
        # 保留原有排序：存在历史记录时，待答下界只用于剪枝。seq 保证平分和截断顺序相同。
        bound = (base[0], pending and not scope["commitments"], *base[2:4], rank, 0)
        queue.append((bound, seq, False, pending, last, pools))
    heapify(queue)
    while queue:
        bound, seq, ready, pending, last, pools = heappop(queue)
        if len(best) == 3 and (bound[0], pending, *bound[2:]) > best[-1][0][:-1]:
            continue
        if ready:
            yield bound, last, pools
            continue
        first = list(_first_choices(last, pools, solo))
        if not first:
            continue
        times, ranks = zip(*first)
        floor = min(times)
        bound = (0, bound[1], 0, 0, min(ranks), (last - max(times) + 59) // 60)
        for mid, routes in pools.items():
            # floor 不晚于所有人的最晚可到时刻，因此裁剪后仍至少留一项。
            row = pools[mid] = routes[bisect_left(routes, floor, key=_at):]
            bound = _merge(bound, _minima(r.cost for r in row))
        heappush(queue, (bound, seq, True, pending, last, pools))


def _order(scope, last, pools, until):
    earliest = {m: routes[0].at for m, routes in pools.items()}
    ordered = []
    for mid, routes in pools.items():
        solo = scope["mandates"][mid]["solo_wait"] * 60
        row = []
        for route in routes:
            wait = last - route.at
            accepted = True
            if wait > solo:
                # 用所有人最早可到时刻作乐观判断。可能有人陪不代表已承诺，完整组合仍由 evaluate 复核。
                provider, accepted = _companion(scope, mid, route.at, last, earliest, until)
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
    until = _coverage(scope)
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
            plan, _ = evaluate(scope, paths, until=until)
            if not plan:
                return
            key = fingerprint(plan)
            for group, reason in (("declined_plans", DECLINED_REASON), ("unavailable_plans", "组合余票不足，等待库存复查")):
                if key in scope.get(group, {}):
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
            if len(best) == 3:
                bound = _merge(lower, suffix[index + 1])
                if bound > best[-1][0][:-1]:
                    # 当前缀和后缀都未锁定待答时，前五维随行内排序单调。跨度可能缩小，不能据此停搜。
                    if not (score[1] or suffix[index + 1][1]) and bound[:5] > best[-1][0][:5]:
                        break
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
    for bound, last, pools in _prioritized(scope, rows, until, best):
        order = _order(scope, last, pools, until)
        if not order:
            continue
        suffix = [_ZERO] * (len(order) + 1)
        earliest = [inf] * (len(order) + 1)
        for i in reversed(range(len(order))):
            minima = _minima(cost for cost, _ in order[i][1])
            suffix[i] = _merge(minima, suffix[i + 1])
            earliest[i] = min(earliest[i + 1], min(r.at for _, r in order[i][1]))
        if len(best) < 3 or suffix[0] <= best[-1][0][:-1]:
            # 最差名次和跨度按 max 合并，故可以提前带入窗口下界而不会重复计分。
            visit(0, (*_ZERO[:4], *bound[4:]), {}, last, -inf, False)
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
