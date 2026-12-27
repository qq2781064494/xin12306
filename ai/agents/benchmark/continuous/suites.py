"""仅评测器可读的固定回归题。历史原答、构造反例与业务目标按不同来源记录。"""

from benchmark.optimizer.holdout import frozen
from benchmark.rsi.cases import archive, challenge, target
from benchmark.rsi.prompt_cases import frozen as original_prompts
from travel.common import digest


# 启用新单位只能扩大已有范围。合并策略对共享反例、同一份历史原答只计一次。
RULES = {"none": (), "explicit_fen": ("fen",), "explicit_yuan": ("yuan",),
         "explicit_money": ("fen", "yuan")}
STATION_HASH = "66fef5526b19446b07e264566d37ad69bfe66d8afdd0d3dfda5de59e37c9711c"
MONEY_HASHES = {
    "explicit_fen": "52d994cf1de66c4c2a8c531b14b415442642d674bb2cb9f9acbf3c3901e93d67",
    "explicit_yuan": "ab068052a4e269fe88d4569bda5e603f30be0aeadaf1812cf6cc3373dcb5846e",
    "explicit_money": "f309a06170dfbc313fbe4e1ff0cfd76f8d2b46ef5863885f2cc34d06fce79329",
}


def money_suite(rule, inputs=()):
    groups = RULES[rule]
    if not groups:
        raise ValueError("无可评测的金额策略")
    rows = [dict(target(data), id=f"target-{n}", source="semantic_reconstruction")
            for n, data in enumerate(inputs, 1)]
    # P1 反例与附加题是已知样本，不将重复运行记为额外独立证据。
    common = [dict(item, source="fixed_injection") for item in challenge(groups[0])
              if item["id"] not in ("cap", "zero", "conflict")]
    if len(common) != 13:
        raise ValueError("反例集变动")
    rows += common
    for unit in groups:
        rows.extend(dict(item, id=unit + "-" + item["id"], source="fixed_injection")
                    for item in challenge(unit) if item["id"] in ("cap", "zero", "conflict"))
    rows.extend(dict(item, source="v21_same_response") for item in archive())
    if (len({r["id"] for r in rows}) != 53 + len(groups) * 3 + len(inputs)
            or digest(rows[len(inputs):]) != MONEY_HASHES[rule]):
        raise ValueError("回放集不完整")
    return rows


def _station_variants():
    # 不接收用户正文和站名。三条合成初始题从此固定，后续轮次都算相同题面重新采集。
    return [
        ("S01", "接驳与到站时限", "我从酒店打车到太原南坐高铁，路上要 32 分钟，已算在内，"
         "列车最早 08:35 开，最晚 15:15 到站。", dict(start="太原南", earliest="08:35", latest="15:15")),
        ("S02", "换乘地铁赶火车", "我先搭地铁赶到无锡东坐火车，去程的地铁时间已经留足。"
         "选上午 09:45 以后开出的火车，只坐二等座。", dict(start="无锡东", earliest="09:45", seat_type="2")),
        ("S03", "步行至上车站", "我从住处步行去宁波乘火车，步行要 17 分钟，我已经预留。"
         "列车到站最迟 16:35。", dict(start="宁波", latest="16:35")),
    ]


def station_suite():
    # M025 只取题面与原有预期；历史预测绝不充当今天稳定提示下的基线结果。
    _, old = original_prompts()
    known = {r["id"]: r for r in frozen()["prompt"]}
    rows = [dict(old[0], id="M025", source="existing_v21_case"),
            dict(known["P04"], split="regression", source="existing_optimizer_case")]
    for key, label, text, fields in _station_variants():
        rows.append(dict(id=key, label=label, split="holdout", source="fixed_synthetic_case",
                         suite="mandates", input={"text": text},
                         expect=dict(fields=fields, clarify=[], forbid=[])))
    rows.extend(dict(known[key], source="existing_optimizer_case") for key in ("P05", "P06", "P07"))
    if digest(rows) != STATION_HASH:
        raise ValueError("接驳固定验收集已变动")
    return rows


def _index(rows):
    return [{key: item[key] for key in ("id", "split", "source")} for item in rows]


def manifest():
    # 预先公布分组、题号与指纹，避免选择器或生成器取得验收答案。
    station = station_suite()
    money = {}
    for rule, units in RULES.items():
        if units:
            rows = money_suite(rule)
            money[rule] = {"rows": _index(rows), "fixed_hash": digest(rows)}
    return dict(schema=1, rules=RULES, version="daily-v1", target_ids=["target-1", "target-2", "target-3"],
                money=money, station={"rows": _index(station), "fixed_hash": STATION_HASH})
