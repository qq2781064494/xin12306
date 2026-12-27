"""P3 独立合成验收集。只有候选和选择策略冻结后，独立执行器才可导入本模块。

模型只能收到单条 input。策略选择器、候选生成器均不可见本模块或其逐例结果。
金额组是固定槽位故障注入，绝不能计为线上反馈、真实模型首答或提示词收益。
所有题面和评分条件手工指定，不以候选的提取函数或验证器计算期望答案。
"""

from hashlib import sha256
import json


# 试题的槽位契约同样冻结，线上新增槽位不自动进入本次实验。
_SLOTS = ("start", "seat_type", "earliest", "latest", "budget", "transfer", "min_transfer",
          "solo_wait", "accompanied_wait", "prefer_late")
VERSION = "travel-optimizer-blind-v1"
FINGERPRINT = "b3eb58bc05014a705b1f9ebf2b43d866e34066ff1b72c5c989518f2dc9b77c7c"


def _case(key, family, split, label, text, fields, *, ask=(), forbid=()):
    return dict(id=key, family=family, split=split, label=label, suite="mandates",
                input={"text": text}, expect=dict(fields=fields, clarify=list(ask), forbid=list(forbid)))


def _money(key, family, split, label, text, fields, *, state="ABSENT", value=None, other=None, ask=()):
    # value 为注入的模型预算原答（元），fields 是独立评分依据（分）。其他槽位也显式给定，
    # 即使模型原答恰好正确，构造过程也不得直接把答案拷给被测程序。
    item = _case(key, family, split, label, text, fields, ask=ask,
                 forbid=() if "budget" in fields else ("budget",))
    slots = {k: dict(state="ABSENT", value=None, quote="") for k in _SLOTS}
    if state != "ABSENT":
        slots["budget"] = dict(state=state, value=value, quote=text)
    for name, (typed, quote) in (other or {}).items():
        slots[name] = dict(state="VALUE", value=typed, quote=quote)
    # text 和 answer 兼容既有确定性回放入口；两种方案必须使用完全相同的原答。
    return dict(item, text=text, answer=dict(slots=slots), source="synthetic_injection")


def _station():
    # 不提供历史输出或预制模型响应。每条题面、时刻、主语独立，未提及的硬字段均不能填。
    rows = [
        _case("P01", "campus_shuttle", "holdout", "校车接驳与发车下界",
              "我离校时搭校车去西安北赶高铁，路上四十分钟已预留好。高铁要选 10:35 及以后开出的。",
              dict(start="西安北", earliest="10:35"), forbid=("solo_wait", "min_transfer")),
        _case("P02", "shared_taxi", "holdout", "拼车分流与本人到站截止",
              "我和同事拼车去赶各自的火车。司机先把同事放在天津西，再送我到天津南。我的那趟火车最晚 16:50 到目的站。",
              dict(start="天津南", latest="16:50"), forbid=("min_transfer",)),
        _case("P03", "two_ends", "holdout", "两端接驳与双时刻边界",
              "清早我骑车到厦门北赶动车，到福州南下车后再坐地铁去上班。我算好了，动车最早 07:25 开，最迟 09:55 抵达。",
              dict(start="厦门北", earliest="07:25", latest="09:55"), forbid=("transfer", "min_transfer")),
        _case("P04", "departure_reschedule", "holdout", "变更接送地与保留席别",
              "接驳车师傅之前记成了大连北，那条安排已取消。请按新的来：师傅这回送我到大连坐火车，我只选一等座。",
              dict(start="大连", seat_type="1")),
        _case("P05", "egress_only", "control", "到达后接驳",
              "我买这段火车票只规定终点和时间：最晚 20:05 抵达成都东。出了站再让亲戚开车接我回家。",
              dict(latest="20:05"), forbid=("start", "earliest")),
        _case("P06", "peer_only", "control", "其他乘客接驳",
              "同伴从宿舍步行到沈阳北坐车是他的安排。我的要求只有二等座，列车最早 12:45 开。",
              dict(seat_type="2", earliest="12:45"), forbid=("start",)),
        _case("P07", "pending_boarding", "control", "上车地点未决",
              "宾馆的车可以送我去长春西，也能送到长春。我还没选好在哪上火车，出发站请再问我。火车最迟 18:25 到终点。",
              dict(latest="18:25"), ask=("start",), forbid=("start",)),
        _case("P08", "fixed_boarding", "control", "明确上车地与另一行程",
              "上次我在济南西下车后换了公交。这次我明确从济南东上车，只坐硬卧，最晚 21:40 到站。",
              dict(start="济南东", seat_type="4", latest="21:40"), forbid=("transfer",)),
    ]
    return [dict(row, source="synthetic_input") for row in rows]


def _fen():
    return [
        _money("F01", "fen_omission", "holdout", "明示分币上限漏提",
               "我的单程车票额度上限为 14283 分。", dict(budget=14283)),
        _money("F02", "fen_omission", "holdout", "漏提分币但保留席别",
               "我的车票额度不得超过 37419 分，只选硬卧。", dict(budget=37419, seat_type="4"),
               other={"seat_type": ("4", "只选硬卧")}),
        _money("F03", "fen_scale", "holdout", "分币错当元时局部澄清",
               "报销系统以分记，给我的车票额度上限为 15107 分。只选一等座。",
               dict(seat_type="1"), state="VALUE", value="15107", ask=("budget",),
               other={"seat_type": ("1", "只选一等座")}),
        _money("F04", "fen_exact", "control", "现有结果不二次换算",
               "我的单程车票额度不得超过 7853 分。", dict(budget=7853), state="VALUE", value="78.53"),
        _money("F05", "fen_group", "control", "群体额度须确认个人份额",
               "我们四个人这趟车票合计最多 63508 分，没有定我自己的上限，请先问我。",
               {}, state="GROUP", ask=("budget",)),
        _money("F06", "fen_clock", "control", "车次时刻与候车分钟",
               "我本人最晚 14:35 到达，独自等车最多 22 分钟。", dict(latest="14:35", solo_wait=22),
               other={"latest": ("14:35", "最晚 14:35 到达"), "solo_wait": (22, "独自等车最多 22 分钟")}),
        _money("F07", "fen_retraction", "control", "撤销旧额度后等待确认",
               "我的车票预算上限是 8849 分。撤回这条，说的是上次的行程；本次预算请再问我。",
               {}, state="UNCLEAR", ask=("budget",)),
        _money("F08", "fen_peer", "control", "引语中的他人预算",
               "室友发了句“我的单程车票额度上限是 19770 分”，那是他的条件。我只要二等座。",
               dict(seat_type="2"), state="OTHER", other={"seat_type": ("2", "我只要二等座")}),
    ]


def _yuan():
    return [
        _money("Y01", "yuan_omission", "holdout", "漏提小数元硬上限",
               "我的车票预算上限是 318.07 元。", dict(budget=31807)),
        _money("Y02", "yuan_omission", "holdout", "整数元与已保留的席别",
               "我这张票最多花 253 元，只选硬座。", dict(budget=25300, seat_type="5"),
               other={"seat_type": ("5", "只选硬座")}),
        _money("Y03", "yuan_scale", "holdout", "元错误缩小百倍不应丢整份草稿",
               "我单程车票额度上限为 416 元，只选软卧。", dict(seat_type="3"),
               state="VALUE", value="4.16", ask=("budget",), other={"seat_type": ("3", "只选软卧")}),
        _money("Y04", "yuan_exact", "control", "已有精确元金额",
               "给我的单程车票额度上限是 92.4 元。", dict(budget=9240), state="VALUE", value="92.40"),
        _money("Y05", "yuan_soft", "control", "弹性预算不是硬上限",
               "车票最好在 164 元左右，贵一点也没关系，具体封顶数额要再问我。",
               {}, state="UNCLEAR", ask=("budget",)),
        _money("Y06", "yuan_two_caps", "control", "可选额度尚未决定",
               "我还没决定单程限额用 198 元还是 235 元，暂时别填预算，回头问我。",
               {}, state="UNCLEAR", ask=("budget",)),
        _money("Y07", "yuan_fee", "control", "另行结算的服务费用",
               "酒店的接送费封顶 64 元，跟车票无关。火车只选硬卧。",
               dict(seat_type="4"), other={"seat_type": ("4", "火车只选硬卧")}),
        _money("Y08", "yuan_pending", "control", "既有澄清不可替本人批准",
               "如果部门签字，我的单程车票预算上限为 492 元。还没签，请先跟我确认。",
               {}, state="UNCLEAR", ask=("budget",)),
    ]


def fingerprint(groups):
    # 指纹涵盖分组、家族、题目、原答、对照和预期，不能仅校验题目数量。
    raw = json.dumps([VERSION, groups], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def frozen():
    """每次生成新对象，避免某个执行臂修改下一臂使用的题目或答案。"""
    groups = {"prompt": _station(), "fen": _fen(), "yuan": _yuan()}
    if fingerprint(groups) != FINGERPRINT:
        raise ValueError("独立盲测集已变更，请另立版本重新冻结")
    return groups


def paired_counts(group, rows):
    """输入单组完整的 {id, before, after} 序列，只向优化器返回聚合计数。

    before 和 after 分别是旧策略、新策略的布尔通过结果。原答与程序校验后的结果
    应分别调用本函数，执行故障另列并阻断发布，不可将漏采题直接剔出分母。
    """
    cases = {item["id"]: item for item in frozen()[group]}
    partitions = {"holdout": {}, "control": {}}
    for row in rows:
        item = cases.pop(row.get("id"), None)
        before, after = row.get("before"), row.get("after")
        if item is None or type(before) is not bool or type(after) is not bool:
            raise ValueError("盲测配对的组别、编号或成绩无效")
        partitions[item["split"]].setdefault(item["family"], []).append((before, after))
    if cases:
        raise ValueError("盲测配对不完整")

    result = {}
    for split, families in partitions.items():
        # 同一族有任一退化即按退化计。仅旧版失败且新版整族通过，才算真正修复一族。
        counts = dict(families=len(families), examples=sum(map(len, families.values())),
                      fixed=0, regressed=0, stable_pass=0, unresolved=0)
        for pairs in families.values():
            if any(old and not new for old, new in pairs):
                counts["regressed"] += 1
            elif all(new for _, new in pairs):
                counts["stable_pass" if all(old for old, _ in pairs) else "fixed"] += 1
            else:
                counts["unresolved"] += 1
        result[split] = counts
    return result
