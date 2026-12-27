"""回放和正式执行共用同一套行程准入及终态登记规则。"""

from .common import require
from .negotiation import current, eligible, evaluate, terms
from .replanning import change, closed, ready

CHECK = "reconcile_booking"
IN_FLIGHT = {"SUBMITTING", "UNKNOWN", "QUEUED", "ACCEPTED"}
LOCAL = {"NEEDS_ACCESS", "NEEDS_PASSENGER", "READY_TO_PREPARE"}


def expire_local(scope, mid=None):
    # 只关闭从未发送至票务方的准备动作；在途记录只能靠原操作号的权威回执结算。
    for op in scope["operations"].values():
        if op["status"] in LOCAL and (mid is None or op["member_id"] == mid):
            op.update(status="EXPIRED", grant=None, passengers=[])


def next_leg(trip, scope, mid, plan_id, now):
    active = scope["active"]
    require(mid not in scope["completed"], "本人已确认本段行程结束", 409)
    require(active and active["id"] == plan_id and not scope["pending"] and not scope["blocked"]
            and not closed(scope, now) and set(active["confirmed"]) == set(scope["participants"])
            and all(ready(trip, scope, m) for m in scope["participants"]), "当前方案不可执行", 409)
    checked, _ = evaluate(scope, active["paths"])
    require(checked and all(c["accepted"] for c in checked["conditions"]), "会合条件已变", 409)
    path = current(scope, mid)
    fixed = scope["fixed"].get(mid, [])
    require(path and len(fixed) < len(path["legs"]) and
            eligible(scope, scope["mandates"][mid], path["legs"], fixed, now), "没有可购买的后续段", 409)
    return len(fixed), path["legs"][len(fixed)]


def finalize(tx, trip, scope, op, *, simulated=False):
    mid = op["member_id"]
    source = "arrival:" + mid
    if op["status"] == "ISSUED":
        # 旧版本的出票仍是事实。先固定已出前缀，再让现有增量求解器重验后续段。
        fixed = scope["fixed"].setdefault(mid, [])
        require(len(fixed) == op["slot"], "固定段与核单结果冲突", 409)
        fixed.append(op["leg"])
        path = current(scope, mid)
        conflict = not path or list(map(terms, path["legs"][:len(fixed)])) != list(map(terms, fixed))
        # 改委托期间可能清空旧候选并等待核单。终态到达后，用已购事实重建，不重查已购区间。
        rebuild = conflict or mid in scope["waiting"] or not scope["options"].get(mid)
        if rebuild or scope["pending"] or op["revision"][0] != scope["revision"]:
            change(tx, trip, scope, "原操作已出票，正在重验后续安排", source=source,
                   block=[mid] if conflict else [], search=[mid] if rebuild else [])
        elif not closed(scope, tx.now):
            tx.schedule(trip, scope, "solve")
    else:
        change(tx, trip, scope, "原操作已关闭，等待重新选择", source=source, block=[mid], search=[mid])
    tx.emit(trip, ("模拟" if simulated else "") + {"ISSUED": "出票已核实", "FAILED": "购票已确定失败",
                   "CANCELED": "排队已取消"}[op["status"]], [mid])
