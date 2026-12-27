"""接驳漏站小型对照：历史失败单列，新题与答案固定，不从被测规则推导期望。"""

import json

from benchmark.score import grade
from travel.common import digest
from travel.interpret import PROMPT, SCHEMA

from .cases import ROOT, archive


def _case(key, split, label, text, fields, clarify=()):
    # 只有 input 发给模型；未列的字段均不得添加。额外澄清沿用原 M 组判分口径。
    return dict(id=key, suite="mandates", split=split, label=label, input={"text": text},
                expect=dict(fields=fields, clarify=list(clarify), forbid=[]))


def frozen():
    # 验证整份 v21 M 组的题目与首答摘要。旧版采集的工作流指纹不冒充本次采集版本。
    original = next(case for case in archive() if case["id"] == "M025")
    archive_file = ROOT / "results/luna-final-v21-test-single.jsonl"
    records = (json.loads(line) for line in archive_file.read_bytes().splitlines())
    record = next(item for item in records if item["id"] == "M025")
    if (record["prediction"] != original["answer"] or record["contract_hash"] != digest([PROMPT, SCHEMA])
            or record["prediction"]["slots"]["start"]["state"] != "ABSENT"):
        raise ValueError("历史凭证、提取契约或缺失类型不符")
    # 重复次数在生成候选前固定，两个版本均按相同题面、相同次数重新采集。
    cases = [dict(id=f"M025-{i}", split="target", suite="mandates", label=f"原题接驳 · 第{i}次",
                  input={"text": original["text"]}, expect=original["expect"]) for i in (1, 2)]
    before = grade(cases[0], record)
    if before["final_pass"] or before["final_errors"] != ["missing_field"]:
        raise ValueError("历史漏站证据没有复现")
    history = dict(id="M025", record_hash=digest(record), before=False)
    cases.extend([
        _case("taxi", "holdout", "打车接驳 · 两端时间",
              "我从住处打车到长沙南乘火车，路上要 25 分钟，已算在内，列车最早 09:40 出发，最晚 13:15 到站。",
              dict(start="长沙南", earliest="09:40", latest="13:15")),
        _case("shuttle", "holdout", "通勤车接驳 · 出发下限",
              "公司通勤车先把我送到南京南坐高铁，路上要 20 分钟。列车最早 10:15 开，别再加通勤时间。",
              dict(start="南京南", earliest="10:15")),
        _case("walk", "holdout", "步行接驳 · 到达上限",
              "我从民宿步行去青岛北坐火车，步行要 12 分钟，我已经预留。列车到站最迟 17:20。",
              dict(start="青岛北", latest="17:20")),
        _case("destination", "control", "下车后接驳不能变成上车站",
              "这趟火车必须在 18:00 前抵达上海虹桥，下火车后我再坐机场巴士，车程 40 分钟。",
              dict(latest="18:00")),
        _case("other", "control", "不混入同行人的上车站",
              "同行人从南昌西上车，我从九江上车，最晚 14:10 到站。",
              dict(start="九江", latest="14:10")),
        _case("ambiguous", "control", "待定车站不得猜测",
              "我还没决定从武汉还是汉口上车，请先问我出发站；只选硬座。",
              dict(seat_type="5"), clarify=["start"]),
    ])
    return history, cases
