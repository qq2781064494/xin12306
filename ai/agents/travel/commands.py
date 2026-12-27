"""本人操作：每条命令只在 Agent 库执行一个短事务。"""

from .common import deadline, epoch, iso, require, uid
from .booking_state import expire_local, IN_FLIGHT
from .replanning import change, closed, invalidate, new_scope, revise_commitment
from .storage import members, trips


def member(trip, subject):
    mid = next((mid for mid, person in trip["members"].items()
                if person["subject"] == subject and person["status"] != "LEFT"), None)
    require(mid)
    return mid


def join(tx, trip, subject, alias):
    require(not any(m["subject"] == subject for m in trip["members"].values()), "此会员已使用过该同行邀请", 409)
    require(len([m for m in trip["members"].values() if m["status"] != "LEFT"]) < 5, "同行人数已满", 409)
    mid = uid()
    trip["members"][mid] = dict(subject=subject, alias=alias, status="ACTIVE", grant=None, revision=1)
    tx.conn.execute(members.insert().values(subject=subject, trip=trip["id"], member=mid))
    trip["revision"] += 1
    tx.emit(trip, alias + " 加入了同行计划")
    return mid


def create(tx, subject, body):
    trip = dict(id=uid(), title=body["title"], members={}, scopes={}, invitations={}, seq=0, revision=0)
    tx.link(trip, trip["id"])
    owner = join(tx, trip, subject, body.pop("alias"))
    trip["owner"] = owner
    require(deadline(body["date"]) > tx.now, "乘车日已过", 422)
    scope = new_scope(tx, trip, body, [owner])
    trip["outbound"] = scope["id"]
    tx.conn.execute(trips.insert().values(id=trip["id"], state=trip))
    return dict(trip_id=trip["id"], scope_id=scope["id"])


def accept(tx, trip, invitation, subject, alias):
    invite = trip["invitations"].get(invitation)
    require(invite)
    scope = trip["scopes"][trip["outbound"]]
    require(not invite["used"] and invite["until"] > tx.now and not closed(scope, tx.now),
            "邀请已使用或过期", 409)
    invite["used"] = True
    mid = join(tx, trip, subject, alias)
    scope["participants"].append(mid)
    change(tx, trip, scope, "新成员已加入，等待委托", block=[mid] if scope["active"] else [],
           source="participants")
    return {"trip_id": trip["id"]}


def membership(tx, trip, mid, action):
    person = trip["members"][mid]
    if action == "leave":
        # 暂停随时可撤销后续权限。彻底退出会删除核单入口，需先把未决原单交代清楚。
        unsettled = any(op["member_id"] == mid and op["status"] in IN_FLIGHT | {"PREPARING", "PREPARED"}
                        for s in trip["scopes"].values() for op in s["operations"].values())
        require(not unsettled, "仍有未核清的票务操作，可先暂停参与，核清后再退出", 409)
    target = {"pause": "PAUSED", "resume": "ACTIVE", "leave": "LEFT"}[action]
    require(action == "leave" or person["status"] != target, "成员状态已变化", 409)
    person["status"] = target
    person["revision"] += 1
    trip["revision"] += 1
    if action != "resume":
        person["grant"] = None
    for scope in trip["scopes"].values():
        if action != "resume":
            expire_local(scope, mid)
            for op in scope["operations"].values():
                if op.get("type") and op["member_id"] == mid:
                    op.update(grant=None, passengers=[])
        if mid not in scope["participants"] or closed(scope, tx.now):
            continue
        scope.get("decisions", {}).pop(mid, None)
        scope.get("tool_plans", {}).pop(mid, None)
        tx.cancel(scope, "search", mid)
        if action != "resume":
            for c in scope["commitments"].values():
                if mid in (c["provider"], c["beneficiary"]) and c["status"] in ("PENDING", "ACCEPTED"):
                    revise_commitment(tx, trip, scope, c, "WITHDRAWN")
        if action == "leave":
            scope["participants"].remove(mid)
            for key in ("mandates", "choices", "waiting", "options", "checks"):
                scope[key].pop(mid, None)
            # 退出者旧条款只作历史，不能投影给随后加入的人；固定票务事实单独保留。
            if scope["active"]:
                scope["history"][scope["active"]["id"]] = scope["active"]
                scope["active"] = None
            scope["blocked"] = list(scope["participants"])
        change(tx, trip, scope, "参与状态变化，需重新确认", block=[] if action == "leave" else [mid],
               search=[mid] if action == "resume" else [], source="participants" if action == "leave" else "mandate:" + mid)
    if action == "leave" and trip["owner"] == mid:
        trip["owner"] = next((m for m in trip["members"] if trip["members"][m]["status"] != "LEFT"), None)
        trip["invitations"].clear()
    tx.emit(trip, person["alias"] + {"pause": " 暂停参与", "resume": " 恢复参与", "leave": " 退出计划"}[action])
    return {"status": target}


def mandate(tx, trip, scope, mid, body):
    old = scope["mandates"].get(mid, {})
    require(body["revision"] == old.get("revision", 0), "委托已更新，请刷新后比较最新条件", 409)
    require(body["start"] != scope["destination"], "出发站与目的站不能相同", 422)
    require(body["solo_wait"] <= body["accompanied_wait"] and body["earliest"] <= body["latest"],
            "请检查个人时间限制", 422)
    body["revision"] += 1
    scope["mandates"][mid] = body
    scope.get("decisions", {}).pop(mid, None)
    scope.get("tool_plans", {}).pop(mid, None)
    # 改排序偏好不冻结原计划；硬条件或披露范围变化则先暂停相关动作。
    soft = {"revision", "prefer_late"}
    hard = old and any(old[k] != v for k, v in body.items() if k not in soft)
    if hard:
        scope["options"].pop(mid, None)
        scope["choices"].pop(mid, None)
    change(tx, trip, scope, "个人委托已更新", block=[mid] if hard else [], search=[mid], source="mandate:" + mid)
    tx.emit(trip, "已保存你的私人委托", [mid])
    return {"revision": body["revision"], "impact": scope["impact"]}


def propose(tx, trip, scope, mid, body):
    require(mid in scope["mandates"], "请先填写本人委托", 422)
    # 只有本人显式发起新一轮协商，才重新考虑本人拒绝过的条款。后台查票不走该命令。
    declined = scope.get("declined_plans", {})
    reopened = [key for key, item in declined.items() if item["member"] == mid
                and (body["refresh"] or item["option"] == body.get("option_id"))]
    for key in reopened:
        del declined[key]
    if body["refresh"]:
        change(tx, trip, scope, "正在核查个人候选", search=[mid])
    else:
        oid = body["option_id"]
        require(scope["mandates"][mid]["share"], "尚未允许共享行程", 403)
        require(any(p["id"] == oid for p in scope["options"].get(mid, [])))
        # 即使基线改变也保留提案，整体求解始终以现在的有效版和重新核验的条款为准。
        if scope["choices"].get(mid) != oid or reopened:
            scope["choices"][mid] = oid
            scope["messages"].append(dict(id=uid(), sender=mid, at=tx.now, action="PROPOSE",
                                          option=oid, base=body["base_version"], source="USER"))
            change(tx, trip, scope, "有新的改约提案", source="arrival:" + mid)
            tx.emit(trip, "已收到新的行程提案", scope["participants"])
    return {"base_version": (scope["active"] or {}).get("version", 0), "revision": scope["revision"]}


def decide(tx, trip, scope, mid, resource, body):
    plan = scope["pending"]
    if scope["active"] and scope["active"]["id"] == resource and scope["active"]["digest"] == body["digest"]:
        require(body["decision"] == "CONFIRM" and mid in scope["active"]["confirmed"], "该版本已生效", 409)
        return {"status": "CONFIRMED"}
    require(plan and plan["id"] == resource and plan["digest"] == body["digest"]
            and epoch(plan["expires_at"]) > tx.now and plan["revision"] == scope["revision"],
            "确认版本已失效，请查看最新差异", 409)
    if mid in plan["confirmed"]:
        require(body["decision"] == "CONFIRM", "已对该版本做出决定", 409)
        return {"status": "CONFIRMED"}
    if body["decision"] == "DECLINE":
        plan["declined"] = mid
        choice = next(p["id"] for p in plan["paths"] if p["member_id"] == mid)
        scope.setdefault("declined_plans", {})[plan["digest"]] = {"member": mid, "option": choice}
        # 会话拒绝也是一次输入变更。撤销旧求解租约，防止结果迟到导致同一组合再次送签。
        scope["revision"] += 1
        tx.cancel(scope, "solve")
        invalidate(tx, scope)
        scope["reason"] = "有成员拒绝此版，等待新提案"
        scope["alternatives"] = []
        scope["impact"].update(confirm=[], notify=list(scope["participants"]))
        scope["counters"] = {}
        scope["decisions"] = {}
        scope["choices"].clear()
        tx.emit(trip, f"v{plan['version']} 未通过", scope["participants"])
        return {"status": "DECLINED"}
    plan["confirmed"].append(mid)
    tx.emit(trip, f"{trip['members'][mid]['alias']} 已确认 v{plan['version']}", scope["participants"])
    if set(plan["confirmed"]) == set(scope["participants"]):
        scope["reason"] = "等待票务复核"
        tx.schedule(trip, scope, "verify", resource)
    return {"status": "CONFIRMED"}


def scope_for(trip, mid, resource):
    scope = next((s for s in trip["scopes"].values() if mid in s["participants"] and
                  (resource == s["id"] or resource in s["commitments"] or resource in s["history"] or
                   any(p and p["id"] == resource for p in (s["active"], s["pending"])))), None)
    require(scope)
    return scope


def update(tx, trip, mid, action, resource, body, grant):
    person = trip["members"][mid]
    if action in ("pause", "resume", "leave"):
        return membership(tx, trip, mid, action)
    require(person["status"] == "ACTIVE" or action == "withdraw", "本人参与已暂停", 403)
    if action in ("invite", "scope"):
        require(trip["owner"] == mid, "仅发起人可操作", 403)
        if action == "invite":
            invite = uid()
            until = min(deadline(trip["scopes"][trip["outbound"]]["date"]), tx.now + 86400)
            require(until > tx.now and not trip["scopes"][trip["outbound"]]["closed"], "邀请已截止", 409)
            trip["invitations"][invite] = dict(used=False, until=until)
            tx.link(trip, invite)
            return dict(invitation_id=invite, expires_at=iso(until))
        people = body.pop("participants")
        require(len(set(people)) == len(people) and all(trip["members"].get(m, {}).get("status") == "ACTIVE"
                                                       for m in people), "成员重复或未加入", 422)
        require(deadline(body["date"]) > tx.now, "乘车日已过", 422)
        scope = new_scope(tx, trip, body, people)
        tx.emit(trip, "新增议题：" + scope["title"], people)
        return {"scope_id": scope["id"]}
    if grant:
        person["grant"] = grant
        person["revision"] += 1
        for s in trip["scopes"].values():
            if mid in s["mandates"] and not closed(s, tx.now) and s["id"] != body.get("scope_id"):
                tx.schedule(trip, s, "search", mid)
    if action == "access":
        return {"expires_at": iso(grant["until"])}
    scope = scope_for(trip, mid, body.get("scope_id", resource))
    require(not closed(scope, tx.now), "议题已结束或过期", 409)
    if action == "mandate":
        return mandate(tx, trip, scope, mid, body)
    if action == "propose":
        return propose(tx, trip, scope, mid, body)
    if action == "decide":
        return decide(tx, trip, scope, mid, resource, body)
    if action == "complete":
        require(not any(o["status"] in ("PREPARING", "SUBMITTING", "UNKNOWN", "QUEUED", "ACCEPTED")
                        for o in scope["operations"].values()), "仍有原单需要核对", 409)
        require(scope["active"] and not scope["blocked"] and not scope["pending"]
                and iso(tx.now)[:10] >= scope["date"], "请于出行当天确认已达成的行程", 409)
        if mid not in scope["completed"]:
            scope["completed"].append(mid)
            expire_local(scope, mid)
        if set(scope["completed"]) == set(scope["participants"]):
            scope["closed"] = True
            tx.emit(trip, "本议题已由全部参与人确认完成", scope["participants"])
        return {"completed": True}
    c = scope["commitments"].get(resource)
    require(c and c["provider"] == mid)
    if action == "withdraw":
        require(c["status"] == "ACCEPTED" and tx.now < epoch(c["until"]), "承诺已结束", 409)
        status = "WITHDRAWN"
    else:
        require(c["status"] == "PENDING" and tx.now < epoch(c["expires_at"]), "答复已失效", 409)
        status = "ACCEPTED" if body["accept"] else "DECLINED"
    revise_commitment(tx, trip, scope, c, status)
    return {"status": status}
