"""同一议题内的依赖、候选和不可变条款。没有跨议题依赖时，不触及返程。"""

from .common import deadline, digest, epoch, iso, on_day, uid
from .negotiation import DECLINED_REASON, arrival, current, eligible, evaluate, fingerprint, solve


def new_scope(tx, trip, goal, people):
    scope = dict(id=uid(), participants=people, **goal, revision=1, version=0,
                 mandates={}, options={}, choices={}, checks={}, waiting={}, fixed={}, operations={},
                 history={}, active=None, pending=None, commitments={}, blocked=[], completed=[],
                 alternatives=[], reason="等待成员委托", round=0, messages=[], dependencies={},
                 impact={}, counters={}, closed=False)
    trip["scopes"][scope["id"]] = scope
    tx.link(trip, scope["id"])
    tx.schedule(trip, scope, "deadline", due=deadline(scope["date"]))
    return scope


def ready(trip, scope, mid):
    return (trip["members"][mid]["status"] == "ACTIVE" and
            scope["mandates"].get(mid, {}).get("share", False) and mid not in scope["waiting"])


def closed(scope, now):
    return scope["closed"] or now >= deadline(scope["date"])


def invalidate(tx, scope):
    if scope["pending"]:
        plan = scope["pending"]
        scope["history"][plan["id"]] = plan
        scope["pending"] = None
        tx.cancel(scope, "expire_plan", plan["id"])
        tx.cancel(scope, "verify", plan["id"])


def index_dependencies(scope, plan):
    # 同时登记可替代的陪同分支，即便当前独自等待就能成立。
    forward, reverse = {}, {}
    for path in plan["paths"]:
        mid = path["member_id"]
        node = "wait:" + mid
        inputs = ["participants", "mandate:" + mid] + ["arrival:" + m for m in scope["participants"]]
        inputs += ["promise:" + cid for cid, c in scope["commitments"].items()
                   if c["beneficiary"] == mid and c["provider"] in scope["participants"]]
        forward[node] = inputs
        for source in inputs:
            reverse.setdefault(source, []).append(node)
    scope["dependencies"] = dict(forward=forward, reverse=reverse, revision=scope["revision"])


def affected(scope, source):
    if source == "participants" or source.startswith("arrival:"):
        # 名单在调用前已经变更，旧索引既可能缺少新成员，也可能包含已退出的人。
        return set(scope["participants"])
    reverse = scope["dependencies"].get("reverse", {})
    todo, visited = [source], set()
    if source.startswith("mandate:"):
        todo.append("wait:" + source.split(":", 1)[1])
    if source.startswith("promise:"):
        # 兼容旧的待答记录。承诺自身就是权威的受益人映射，不必等下一轮重建索引。
        promise = scope["commitments"].get(source.split(":", 1)[1])
        if promise:
            todo.append("wait:" + promise["beneficiary"])
    while todo:
        item = todo.pop()
        if item not in visited:
            visited.add(item)
            todo.extend(reverse.get(item, ()))
    return {item.split(":")[1] for item in visited if item.startswith("wait:")}.intersection(scope["participants"])


def change(tx, trip, scope, reason, *, block=(), search=(), source="", reset=True):
    """同事务阻断、作废过时签名、产生后继工作。仅为待查的个人重新调用 MCP。"""
    from .booking_state import expire_local
    expire_local(scope)
    invalidate(tx, scope)
    if source == "participants":
        scope["dependencies"] = {}
    if search or source == "participants" or source.startswith(("arrival:", "mandate:")):
        # 新路线可能令旧的陪同请求不再适用；相同时窗由下一次求解复用，其余见下方清理。
        scope["counters"] = {}
    scope["revision"] += 1
    scope["reason"] = reason
    scope["alternatives"] = []
    if reset:
        scope["round"] = 0
        scope.pop("expansion", None)
    scope["blocked"] = sorted(set(scope["blocked"]).union(block))
    scope["impact"] = {"source": source, "recheck": sorted(affected(scope, source)),
                       "search": sorted(search), "confirm": [], "notify": []}
    if getattr(tx, "local_planning", False) is True:
        # 本机协作仅维护议题和私人条件，不能显示正在查票、需要授权或候选已失效。
        scope["blocked"] = []
        scope["impact"]["search"] = []
        scope["reason"] = "同行计划已更新"
        return
    if closed(scope, tx.now):
        return
    for mid in search:
        if mid in scope["mandates"] and trip["members"][mid]["status"] == "ACTIVE":
            scope["waiting"][mid] = "正在更新本人候选"
            tx.schedule(trip, scope, "search", mid)
    tx.schedule(trip, scope, "solve")


def revise_commitment(tx, trip, scope, c, status):
    c["status"] = status
    c["revision"] += 1
    tx.cancel(scope, "expire_promise", c["id"])
    tx.cancel(scope, "remind", c["id"])
    # 撤回只影响真正依赖该承诺的人。若仍能独等或有其他有效承诺，保留原计划。
    block = []
    mid = c["beneficiary"]
    if scope["active"] and status != "ACCEPTED":
        plan, _ = evaluate(scope, scope["active"]["paths"])
        if not plan or any(not item["accepted"] and item["beneficiary"] == mid for item in plan["conditions"]):
            block.append(mid)
    change(tx, trip, scope, "会合承诺已更新，正在复核", block=block, source="promise:" + c["id"])
    tx.emit(trip, {"ACCEPTED": "已同意陪同", "DECLINED": "已拒绝陪同", "EXPIRED": "陪同请求已到期",
                   "WITHDRAWN": "陪同承诺已撤回"}[status], [c["provider"], mid])


def ask(tx, trip, scope, condition, option):
    keys = ("provider", "beneficiary", "place", "from", "until")
    for old in scope["commitments"].values():
        if old["status"] == "PENDING" and all(old[k] == condition[k] for k in keys):
            return True
    due = min(tx.now + 1800, deadline(scope["date"]), epoch(condition["from"]))
    if due <= tx.now:
        return False
    c = {k: condition[k] for k in keys}
    # 组合求解可能选中与本人建议不同的车次或提供人，此时只能记为程序发出的请求。
    advice = scope.get("decisions", {}).get(c["beneficiary"], {})
    linked = (advice.get("action") == "ASK_COMMITMENT" and advice.get("option") == option
              and advice.get("status") in ("MODEL", "CORRECTED")
              and scope.get("decision_revision") == scope["revision"]
              and c["provider"] in advice.get("available_providers", [])
              and c["from"] == advice.get("wait_from") and c["until"] == advice.get("wait_until"))
    if advice.get("condition_review") and (not linked or advice.get("requested_provider") != c["provider"]):
        # 定向轮的人工请示、无效收件人和失效候选都不能变成自动发给另一人的请求。
        return False
    c.update(option=option, scope_revision=scope["revision"], source=advice["status"] if linked else "AGENT",
             decision_key=advice["key"] if linked else None)
    c.update(id=uid(), scope_id=scope["id"], status="PENDING", expires_at=iso(due), revision=1)
    scope["commitments"][c["id"]] = c
    tx.link(trip, c["id"])
    tx.schedule(trip, scope, "expire_promise", c["id"], due)
    if due - tx.now > 300:
        tx.schedule(trip, scope, "remind", c["id"], due - 300)
    tx.emit(trip, "有一项陪同请求等待答复", [c["provider"], c["beneficiary"]])
    return True


def counter(own, earliest, latest, original):
    """私人代理只读本人已过滤的候选和对方愿意共享的时窗，不接触对方委托。"""
    if original and earliest <= arrival(original) <= latest:
        return None
    return next((p for p in own if earliest <= arrival(p) <= latest), None)


def exchange(tx, trip, scope):
    scope["counters"] = {}
    # 先针对本人明确提出的改车时窗发问。答复只是额外候选，不能删除联改分支。
    for sender, choice in sorted(scope["choices"].items()):
        proposal = next((p for p in scope["options"][sender] if p["id"] == choice), None)
        if not proposal:
            continue
        center, tolerance = arrival(proposal), scope["max_gap"] * 60
        last = min(center + tolerance, int(on_day(scope["date"], scope["latest"]).timestamp()))
        for mid in scope["participants"]:
            if mid in scope["choices"]:
                continue
            advice = scope.get("decisions", {}).get(mid)
            if advice and advice["status"] != "FALLBACK":
                # 有效模型答复只能使用本人这一轮的候选；不把程序自行推算说成模型反提。
                answer = next((p for p in scope["options"][mid] if advice["action"] == "COUNTER"
                               and p["id"] == advice["option"] and center - tolerance <= arrival(p) <= last), None)
            else:
                answer = counter(scope["options"][mid], center - tolerance, last, current(scope, mid))
            if not answer:
                continue
            scope["counters"][mid] = answer["id"]
            key = digest([scope["revision"], sender, choice, mid, answer["id"]])
            if any(msg["id"] == key for msg in scope["messages"]):
                continue
            source = advice["status"] if advice and advice["status"] != "FALLBACK" else "AGENT"
            scope["messages"].append(dict(id=key, at=tx.now, sender=mid, recipient=sender, source=source,
                action="COUNTER", option=answer["id"], reply_to=choice, base=(scope["active"] or {}).get("version", 0),
                revision=scope["revision"], decision_key=advice["key"] if source != "AGENT" else None,
                window=[iso(center - tolerance), iso(last)], round=scope["round"] + 1))
            train = answer["legs"][-1]["train"]
            tx.emit(trip, f"{trip['members'][mid]['alias']} 的助手提出 {train}，可在约定时段会合", [sender, mid])


def reconcile(tx, trip, scope, max_rounds=3):
    people = scope["participants"]
    if closed(scope, tx.now) or len(people) < 2 or not all(ready(trip, scope, m) for m in people):
        return
    # 只用仍能通过本人复核的选项；未决外部操作始终优先于换车。
    if any(op["status"] in ("SUBMITTING", "UNKNOWN", "ACCEPTED", "QUEUED") for op in scope["operations"].values()):
        scope["reason"] = "正在核对原单"
        return
    for mid in people:
        scope["options"][mid] = [p for p in scope["options"].get(mid, []) if
            eligible(scope, scope["mandates"][mid], p["legs"], scope["fixed"].get(mid, []), tx.now)]
    exchange(tx, trip, scope)
    scope["unavailable_plans"] = {k: until for k, until in scope.get("unavailable_plans", {}).items()
                                  if until > tx.now}
    plans, reason = solve(scope)
    scope["alternatives"] = plans
    scope["reason"] = reason
    for c in scope["commitments"].values():
        if c["status"] != "PENDING":
            continue
        # 替代路线被选定后关闭孤立待办，旧页面答复和定时器都不能重新激活它。
        if not plans or not any(all(c[k] == new[k] for k in ("provider", "beneficiary", "place", "from", "until"))
                                for new in plans[0]["conditions"]):
            c["status"] = "WITHDRAWN"
            c["revision"] += 1
            tx.cancel(scope, "expire_promise", c["id"])
            tx.cancel(scope, "remind", c["id"])
            tx.emit(trip, "候选已改变，原陪同请求已关闭", [c["provider"], c["beneficiary"]])
    if not plans:
        if reason == DECLINED_REASON:
            # 相同条款不会因再次查票获得许可，等待成员提出不同的方案。
            return
        # 逐层扩搜。即便首批回包没有变化，余下成员也须得到一次搜索机会。
        expansion = scope.setdefault("expansion", {"pending": [], "visited": []})
        if expansion["pending"] or scope["round"] >= max_rounds:
            return
        candidates = [m for m in people if m not in expansion["visited"] and
                      (not scope["fixed"].get(m) or scope["fixed"][m][-1]["end"] != scope["destination"])]
        if not candidates:
            return
        if scope["round"] == 0:
            neighbors = [m for m in candidates if m not in scope["impact"].get("search", [])]
            candidates = (neighbors or candidates)[:1]
        scope["round"] += 1
        expansion["pending"] = candidates
        expansion["visited"].extend(candidates)
        for mid in candidates:
            tx.schedule(trip, scope, "search", mid, tx.now + 20)
        return
    scope.pop("expansion", None)
    best = plans[0]
    unmet = [c for c in best["conditions"] if not c["accepted"]]
    missing_recipient = False
    if unmet:
        # 相互等待也必须由每一位承担人明确回答，条件本身不能递归证明同意。
        options = {path["member_id"]: path["id"] for path in best["paths"]}
        for c in unmet:
            if not ask(tx, trip, scope, c, options[c["beneficiary"]]):
                missing_recipient = True
    # 首次发起的待答项也必须在本次事务内入图，不能等到答复之后。
    index_dependencies(scope, best)
    if unmet:
        scope["reason"] = ("尚未确定陪同安排，请核对个人候选或等待条件" if missing_recipient
                           else "还需成员明确答复会合条件")
        return
    if scope["active"] and scope["active"]["digest"] == best["digest"] and not scope["blocked"]:
        scope["reason"] = reason or "已达成同行安排，尚未锁座"
        return
    if scope["pending"] and scope["pending"]["digest"] == best["digest"]:
        return
    invalidate(tx, scope)
    due = min([tx.now + 3600, deadline(scope["date"])] +
              [epoch(leg["departure"]) for p in best["paths"] for leg in p["legs"][len(scope["fixed"].get(p["member_id"], [])):]])
    if due <= tx.now:
        return
    scope["version"] += 1
    base = (scope["active"] or {}).get("version", 0)
    plan = dict(best, id=uid(), version=scope["version"], base_version=base,
                revision=scope["revision"], expires_at=iso(due), confirmed=[])
    scope["pending"] = plan
    scope["impact"].update(confirm=list(people), notify=[])
    tx.link(trip, plan["id"])
    tx.schedule(trip, scope, "expire_plan", plan["id"], due)
    tx.emit(trip, f"{scope['title']} v{plan['version']} 等待确认", people)


def promote(tx, trip, scope, plan, paths):
    # 复核发生在事务之外。提交时重新检查当前输入、身份、原版本和完整条款。
    if (scope["pending"] != plan or plan["revision"] != scope["revision"] or closed(scope, tx.now)
            or plan["digest"] in scope.get("declined_plans", {})
            or plan["base_version"] != (scope["active"] or {}).get("version", 0)
            or epoch(plan["expires_at"]) <= tx.now or set(plan["confirmed"]) != set(scope["participants"])):
        return False
    for path in paths:
        mid = path["member_id"]
        if not ready(trip, scope, mid) or not eligible(scope, scope["mandates"][mid], path["legs"],
                                                      scope["fixed"].get(mid, []), tx.now):
            return False
    checked, _ = evaluate(scope, paths)
    if not checked or fingerprint(checked) != plan["digest"]:
        return False
    if scope["active"]:
        scope["history"][scope["active"]["id"]] = scope["active"]
    scope.update(active=plan, pending=None, blocked=[], choices={}, completed=[], alternatives=[],
                 reason="已达成同行安排，尚未锁座", round=0)
    tx.cancel(scope, "expire_plan", plan["id"])
    tx.emit(trip, f"{scope['title']} v{plan['version']} 已达成", scope["participants"])
    return True
