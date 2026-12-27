"""按接收人构造投影。任何视图都不直接序列化旅行聚合或工具原文。"""

import sqlalchemy as sa

from .booking import public as booking_view
from .common import deadline, epoch, iso, require
from .negotiation import issued_conflict, terms
from .storage import events, inbox, jobs, members, trips
from .tool_plan import describe


def status(scope, now):
    if scope["closed"]:
        return "COMPLETED"
    if deadline(scope["date"]) <= now:
        return "EXPIRED"
    if scope["pending"] and epoch(scope["pending"]["expires_at"]) > now:
        return "PENDING"
    if scope["blocked"]:
        return "BLOCKED"
    if scope["active"]:
        return "AGREED"
    if len(scope["mandates"]) < len(scope["participants"]):
        return "COLLECTING"
    return "NEGOTIATING"


def summary(trip, mid, now):
    scopes = [s for s in trip["scopes"].values() if mid in s["participants"]]
    states = {status(s, now) for s in scopes}
    state = "ACTIVE"
    if trip["members"][mid]["status"] == "PAUSED":
        state = "PAUSED"
    elif states == {"COMPLETED"}:
        state = "COMPLETED"
    elif states <= {"COMPLETED", "EXPIRED"}:
        state = "EXPIRED"
    elif sum(p["status"] != "LEFT" for p in trip["members"].values()) < 2:
        state = "INVITING"
    return dict(id=trip["id"], title=trip["title"], status=state)


def list_trips(tx, subject):
    rows = tx.conn.execute(sa.select(trips.c.state, members.c.member).join(
        members, trips.c.id == members.c.trip).where(members.c.subject == subject))
    return {"trips": [summary(t, mid, tx.now) for t, mid in rows if t["members"][mid]["status"] != "LEFT"]}


def public_plan(scope, plan):
    if not plan:
        return None
    result = {k: plan.get(k) for k in ("id", "version", "digest", "gap", "changed", "capacity", "expires_at")}
    result["confirmed"] = plan.get("confirmed", [])
    result["paths"] = [dict(member_id=p["member_id"], legs=list(map(terms, p["legs"]))) for p in plan["paths"]
                       if scope["mandates"].get(p["member_id"], {}).get("share")]
    # 历史正文不可改，展示时另按当前承诺做投影，撤回后不再声称仍有人陪同。
    result["conditions"] = [c for c in plan["conditions"] if c["accepted"] and any(
        other["provider"] == c["provider"] and other["beneficiary"] == c["beneficiary"]
        and other["status"] == "ACCEPTED" and other["place"] == c["place"]
        and other["from"] <= c["from"] and other["until"] >= c["until"]
        for other in scope["commitments"].values())]
    return result


def shared(tx, trip, mid):
    view = summary(trip, mid, tx.now)
    view["members"] = [dict(id=k, alias=v["alias"], status=v["status"]) for k, v in trip["members"].items()]
    view["scopes"] = []
    for s in trip["scopes"].values():
        if mid not in s["participants"]:
            continue
        record = {k: s[k] for k in ("id", "title", "participants", "date", "destination", "latest", "max_gap",
                                    "same_train", "blocked", "reason", "revision")}
        due = tx.conn.scalar(sa.select(sa.func.min(jobs.c.due)).where(jobs.c.scope == s["id"]))
        state = status(s, tx.now)
        pending = public_plan(s, s["pending"]) if state == "PENDING" else None
        active = public_plan(s, s["active"])
        if active:
            active["expires_at"] = None
            verification = s.get("verification", {})
            if verification.get("plan_id") == active["id"] and verification.get("capacity"):
                active.update(capacity=verification["capacity"], checked_at=verification["at"])
        others = [public_plan(s, p) for p in s["alternatives"]
                  if not any(x and x["digest"] == p["digest"] for x in (pending, active))]
        record.update(status=state, active=active, pending=pending, alternatives=others,
                      next_check=iso(due) if due and state not in ("COMPLETED", "EXPIRED") else None)
        view["scopes"].append(record)
    return view


def todo(s, mid, now):
    if status(s, now) in ("EXPIRED", "COMPLETED"):
        return "议题已结束"
    if mid not in s["mandates"]:
        return "填写你的私人委托"
    if issued_conflict(s, mid):
        # 已出票不能靠等待库存修复，也不能由 Agent 自动退改；具体原因只交本人核对。
        return "已出票行程与当前委托冲突，请本人核对车票并调整委托；系统不会自动退改"
    if mid in s["waiting"]:
        return s["waiting"][mid]
    if not s["mandates"][mid]["share"]:
        return "本人候选仅自己可见，参与协商需允许共享行程"
    if any(c["provider"] == mid and c["status"] == "PENDING" and epoch(c["expires_at"]) > now
           for c in s["commitments"].values()):
        return "请答复同行成员的陪同请求"
    if status(s, now) == "PENDING":
        return "等待其他答复或票务复核" if mid in s["pending"]["confirmed"] else "请核对并答复新版本"
    if not s["options"].get(mid):
        return "已查范围暂无可行选项，可修改条件或等待复查"
    if s["active"] and not s["blocked"]:
        return ""
    return s["reason"] or "等待其他成员"


def private(trip, mid, now, simulated):
    grant = trip["members"][mid]["grant"]
    own = dict(member_id=mid, is_owner=trip["owner"] == mid, scopes=[], commitments=[],
               mode="SIMULATED" if simulated else "PLANNING_ONLY",
               has_access=simulated or bool(grant and grant["until"] > now))
    for s in trip["scopes"].values():
        if mid not in s["participants"]:
            continue
        decision = s.get("decisions", {}).get(mid)
        # 旧轮决策仅供内部缓存，换车、撤回或其他输入改变后不再当作现有建议展示。
        if s.get("decision_revision") != s["revision"]:
            decision = None
        visible = {k: decision[k] for k in ("provider", "model", "action", "train", "reason", "issue",
                   "at", "elapsed_ms", "status")} if decision else None
        if visible and decision.get("assessment"):
            visible["assessment"] = decision["assessment"]
        own["scopes"].append(dict(id=s["id"], mandate=s["mandates"].get(mid), todo=todo(s, mid, now),
            operations=[booking_view(op, now) for op in s["operations"].values()
                        if op.get("type") and op["member_id"] == mid],
            fixed_count=len(s["fixed"].get(mid, [])),
            decision=visible, tool_plan=describe(s.get("tool_plans", {}).get(mid)),
            completed=mid in s["completed"], options=[{"id": p["id"], "legs": list(map(terms, p["legs"]))}
            for p in s["options"].get(mid, [])], **({"observed_at": None} | s["checks"].get(mid, {}))))
        # 内部关联键和他人候选 ID 只用于服务端审计，不属于双方应答页面。
        own["commitments"].extend(
            {k: c[k] for k in ("id", "scope_id", "provider", "beneficiary", "place", "from", "until",
                               "expires_at", "revision", "status", "source") if k in c}
            for c in s["commitments"].values() if mid in (c["provider"], c["beneficiary"]))
    return own


def feed(tx, trip, mid, after):
    require(after <= trip["seq"], "事件游标不可用", 409)
    # 先按收件人过滤再分页；客户端只能取得自己入组后有权看到的事件。
    query = sa.select(events).join(inbox, (events.c.trip == inbox.c.trip) & (events.c.seq == inbox.c.seq))
    rows = tx.conn.execute(query.where(events.c.trip == trip["id"], inbox.c.member == mid,
                                       events.c.seq > after).order_by(events.c.seq).limit(100)).all()
    return {"events": [dict(seq=r.seq, at=iso(r.at), message=r.message) for r in rows],
            "cursor": rows[-1].seq if rows else after}
