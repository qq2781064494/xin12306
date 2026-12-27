"""一次私人行动的工具计划；模型只看授权能力，不构造 URL、身份或业务参数。"""

from .advisor import InvalidSuggestion, checked, enum, obj
from .common import digest, iso

DIRECT = "search_direct"
TRANSFER = "search_journeys"
MEMORY = "memo_memory_search"
RULES = "kb_ask"
STATUS = "get_booking_status"
TOOLS = (DIRECT, TRANSFER, MEMORY, RULES, STATUS)
PLAN = obj({"steps": {"type": "array", "items": enum(*TOOLS)},
            "action": enum("READ", "ASK_USER", "REAUTHORIZE", "WAIT", "KEEP", "RECONCILE")})
GUIDE = """你是私人出行助手，请选择完成当前目的所需的最少工具和顺序。只返回结构化计划。
只允许使用 allowed 中的工具，禁止买票或签字。SEARCH 先查直达，可按授权续查一次同站中转；
只有已明确允许中转且未固定首程才可扩展。目标为尽量减少换乘时，初查可以只查直达。
之前未找到合适直达或当前方案含中转时，需保留获准中转搜索。已出票到终点 KEEP。
VERIFY 只按原段直达复核。MEMORY 仅本人授权记忆；RULE 仅授权知识证据。缺用户输入时 ASK_USER。
在途结果不明优先 RECONCILE 原单，无核单权限时步骤为空，禁止搜新票。权限失效 REAUTHORIZE。暂不可用 WAIT。
仅 SEARCH 在权威窗口 CLOSED 时 WAIT，UNKNOWN 不推断窗口状态。
READ 按调用顺序列出步骤，RECONCILE 仅列已获准的核单工具，其他动作步骤为空。"""

LABELS = {
    DIRECT: "查直达余票", TRANSFER: "查一次同站中转", MEMORY: "查本人偏好",
    RULES: "检索规则依据", STATUS: "按原操作号核单",
}
STOP = {"WAIT": "等待依赖恢复", "REAUTHORIZE": "等待本人恢复授权", "KEEP": "保留已出票行程",
        "ASK_USER": "等待本人补充条件", "RECONCILE": "等待原订单核实"}


def allowed_plans(data):
    """返回服务端可执行范围，与模型建议独立。受理不明时优先核单，不释放行程槽。"""
    allowed = set(data["allowed"])
    if data["operation"] == "IN_FLIGHT":
        tools = [STATUS] if STATUS in allowed and data["access"] == "VALID" else []
        return [dict(action="RECONCILE", steps=tools)]
    if data["goal"] in ("SEARCH", "VERIFY") and data["fixed"] == "COMPLETE":
        return [dict(action="KEEP", steps=[])]
    if data["access"] != "VALID":
        return [dict(action="REAUTHORIZE", steps=[])]
    if not data["complete"]:
        return [dict(action="ASK_USER", steps=[])]
    if data["goal"] == "SEARCH" and data.get("window") == "CLOSED":
        return [dict(action="WAIT", steps=[])]
    required = {"SEARCH": DIRECT, "VERIFY": DIRECT, "MEMORY": MEMORY, "RULE": RULES}[data["goal"]]
    if required not in allowed:
        return [dict(action="WAIT", steps=[])]
    simple = dict(action="READ", steps=[required])
    if data["goal"] != "SEARCH" or data["fixed"] == "PREFIX" or not data["transfer"] or TRANSFER not in allowed:
        return [simple]
    expanded = dict(action="READ", steps=[DIRECT, TRANSFER])
    if data["last"] in ("NO_MATCH", "TRANSFER"):
        return [expanded]
    return [simple, expanded]


def plan_schema(data):
    """限定状态机动作、工具范围和长度；顺序仍由业务校验，使用 CLI 支持的基础类型。"""
    legal = allowed_plans(data)
    tools = list(dict.fromkeys(step for p in legal for step in p["steps"]))
    lengths = [len(p["steps"]) for p in legal]
    return obj({"steps": {"type": "array", "items": enum(*(tools or TOOLS)),
                          "minItems": min(lengths), "maxItems": max(lengths)},
                "action": enum(*dict.fromkeys(p["action"] for p in legal))})


def plan_contract(schema):
    """轨迹按契约字段识别工具计划，兼容历史宽契约与当前状态限定契约。"""
    return isinstance(schema, dict) and set(schema.get("properties", {})) == {"steps", "action"}


def validate_plan(data, plan):
    legal = allowed_plans(data)
    # 对唯一的流程转移直接使用业务状态机；任何请求未授权工具的提议均拒绝并记录。
    if any(step not in data["allowed"] for step in plan["steps"]):
        raise InvalidSuggestion("要求使用未授权的工具")
    if len(legal) == 1:
        # 唯一流程由状态机决定，包括原单未决时只核单；不能让目录中的其他工具绕过阶段限制。
        return legal[0]
    if plan not in legal:
        raise InvalidSuggestion("工具、顺序、授权或任务状态不匹配")
    return plan


def search_context(scope, mid):
    own = scope["mandates"][mid]
    fixed = scope["fixed"].get(mid, [])
    state = "NONE" if not fixed else ("COMPLETE" if fixed[-1]["end"] == scope["destination"] else "PREFIX")
    pending = any(op.get("member_id") == mid and op["status"] in ("SUBMITTING", "UNKNOWN", "QUEUED", "ACCEPTED")
                  for op in scope["operations"].values())
    authorized = bool(own["transfer"] and not fixed)
    # 生效中转不因新建直达草案而失效，两份版本都要保留必要的查询覆盖。
    has_transfer = any(p["member_id"] == mid and len(p["legs"]) > 1
                       for plan in (scope.get("pending"), scope.get("active")) if plan for p in plan["paths"])
    last = "NEW"
    if has_transfer:
        last = "TRANSFER"
    elif mid in scope["checks"]:
        last = "MATCH" if scope["options"].get(mid) else "NO_MATCH"
    return dict(goal="SEARCH", access="VALID", fixed=state, complete=bool(own["start"] and scope["destination"]),
                operation="IN_FLIGHT" if pending else "NONE", transfer=authorized, last=last,
                window=scope["checks"].get(mid, {}).get("window", "UNKNOWN"),
                allowed=[DIRECT, TRANSFER] if authorized else [DIRECT])


async def select_search(client, scope, mid, now):
    data = search_context(scope, mid)
    legal = allowed_plans(data)
    if legal[0]["action"] != "READ":
        return dict(legal[0], status="GATE", calls=0)
    key = digest([data, scope["mandates"][mid].get("revision"), client.provider if client else None,
                  client.model if client else None, GUIDE])
    previous = scope.get("tool_plans", {}).get(mid)
    if previous and previous.get("key") == key and previous.get("status") in ("MODEL", "FALLBACK"):
        return dict(previous, calls=0)
    # 无实际选择时不消耗模型预算；只有授权中转且存在多个可行工具序列时交给模型。
    selected, status, attempts = legal[-1], "RULE", []
    if client and len(legal) > 1:
        outcome = await checked(client, GUIDE, data, plan_schema(data), lambda p: validate_plan(data, p))
        selected, status, attempts = outcome.value or legal[0], outcome.status, outcome.attempts
    return dict(selected, status=status, key=key, calls=len(attempts), at=iso(now), attempts=attempts)


def describe(plan):
    if not plan:
        return None
    message = "，再".join(LABELS[k] for k in plan["steps"]) or STOP.get(plan["action"], "等待检查")
    return {"status": plan["status"], "steps": plan["steps"], "summary": message, "at": plan.get("at")}
