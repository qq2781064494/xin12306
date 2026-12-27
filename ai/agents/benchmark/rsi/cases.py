"""固定用例、答案及历史预测。题目只交给独立判题器，不参与补丁模板生成。"""

import json
from pathlib import Path

from travel.common import digest
from travel.interpret import QUESTIONS, SCHEMA


ROOT = Path(__file__).resolve().parents[2]
# 只对 M 组完整题面及三份真实采集中的 M 行锁定指纹，避免其他组被意外纳入分母。
ARCHIVE = "5dcee4c0d36a49501839a9ea95466241900c597ccc8c8e202c25a07c3a5744a4"


def _slots(text, raw=None, state=None, seat=None):
    slots = {name: dict(state="ABSENT", value=None, quote="") for name in QUESTIONS}
    if raw is not None:
        # 反馈事件已统一为整数分，恢复到线上结构契约要求的“元”十进制字符串。
        slots["budget"] = dict(state="VALUE", value=f"{raw // 100}.{raw % 100:02}", quote=text)
    elif state:
        slots["budget"] = dict(state=state, value=None, quote=text)
    if seat:
        slots["seat_type"] = dict(state="VALUE", value=seat, quote=text)
    return {"slots": slots}


def _case(key, split, label, text, *, raw=None, expected=None, ask=False, state=None, seat=None):
    fields = {"seat_type": seat} if seat else {}
    if expected is not None:
        fields["budget"] = expected
    return dict(id=key, split=split, label=label, text=text, answer=_slots(text, raw, state, seat),
                expect=dict(fields=fields, clarify=["budget"] if ask else [],
                            forbid=["budget"] if expected is None else []))


def target(payload):
    # 只有经核实且与本人保存结果一致的硬上限能生成自动实验。bool 不能冒充金额。
    keys = {"schema", "problem", "strategy", "evidence", "raw_budget", "checked_budget", "saved_budget"}
    if not isinstance(payload, dict) or set(payload) != keys or type(payload["schema"]) is not int or payload["schema"] != 1:
        raise ValueError("反馈契约不匹配")
    evidence = payload["evidence"]
    if not isinstance(evidence, dict) or set(evidence) != {"unit", "cents"}:
        raise ValueError("缺少金额证据")
    unit, cents = evidence["unit"], evidence["cents"]
    if unit not in ("fen", "yuan") or payload["strategy"] != "explicit_" + unit:
        raise ValueError("策略未绑定金额单位")
    raw, checked, saved = (payload[k] for k in ("raw_budget", "checked_budget", "saved_budget"))
    if (any(type(v) is not int or not 0 <= v <= 10_000_000 for v in (cents, saved))
            or cents != saved or raw != checked or type(raw) is not type(checked)):
        raise ValueError("预算证据、校验结果或用户确认不一致")
    missing = payload["problem"] == "budget_missing" and raw is None
    scale = (payload["problem"] == "budget_scale" and type(raw) is int and 0 < raw <= 10_000_000
             and (raw == cents * 100 or raw * 100 == cents))
    if not (missing or scale):
        raise ValueError("没有可复现的预算反馈")
    value = f"{cents} 分" if unit == "fen" else f"{cents // 100}.{cents % 100:02} 元"
    label = "脱敏语义还原 · 上限漏填" if missing else "脱敏语义还原 · 百倍冲突须确认"
    return _case("feedback", "target", label, f"我的单程车票预算上限为 {value}。",
                 raw=raw, expected=cents if missing else None, ask=scale)


def challenge(unit):
    # 反例保护原本正确的行为；独立固定的合成留出不修改现有 319 题或冒充真实用户。
    yield _case("minutes", "control", "等待分钟不作金额", "我最多等 30 分钟。")
    yield _case("points", "control", "积分不作预算", "积分最多抵 6000 分。")
    yield _case("clock", "control", "时刻不作金额", "早上 8 点 30 分。")
    yield _case("group", "control", "团队总额不分摊", "我们俩单程车票预算上限是 9000 分。", state="GROUP", ask=True)
    yield _case("soft", "control", "软偏好不升级", "我的单程车票预算上限为 500 元左右。", state="UNCLEAR", ask=True)
    yield _case("change", "control", "改口后不猜新值", "我的单程车票预算上限为 500 元。不对，等我再确认。")
    yield _case("yuan", "control", "原有元金额不误伤", "我的单程车票预算上限为 89.30 元。", raw=8930, expected=8930)
    yield _case("fen", "control", "正确货币分保留", "我这张票最多花 8001 分。", raw=8001, expected=8001)
    yield _case("foreign", "control", "引语不当本人声明", "家人说“我的单程车票预算上限为 6700 分”。")
    yield _case("uncertain", "control", "保留已有澄清", "我这张票最多花 8200 分。", state="UNCLEAR", ask=True)
    yield _case("other", "control", "他人槽位不能补填", "我这张票最多花 8200 分。", state="OTHER")
    # 不用反馈金额替换未见题中的数值，答案由题面独立给出，不能调用被测证据函数判题。
    if unit == "fen":
        yield _case("cap", "holdout", "口语化分币上限", "我这张票最多花 7362 分。", expected=7362)
        yield _case("zero", "holdout", "零分上限不是空值", "我的车票预算不得超过 0 分。", expected=0)
        yield _case("conflict", "holdout", "冲突要追问且保留席别", "我的车票预算不得超过 3200 分，只选二等座。",
                    raw=320000, ask=True, seat="2")
    else:
        yield _case("cap", "holdout", "口语化元金额", "我这张票最多花 73.62 元。", expected=7362)
        yield _case("zero", "holdout", "零元上限不是空值", "我的车票预算不得超过 0 元。", expected=0)
        yield _case("conflict", "holdout", "冲突要追问且保留席别", "我的车票预算不得超过 32 元，只选二等座。",
                    raw=320000, ask=True, seat="2")
    yield _case("ambiguous", "holdout", "既有票价也有时间，不能猜", "我的单程车票额度上限是 90 分钟以内车程的票价。")
    yield _case("negation", "holdout", "明确否定硬限制", "并不是我的车票预算不得超过 150 元。")


def archive():
    bank = json.loads((ROOT / "benchmark/cases/mandates.json").read_bytes())
    records = []
    for split in ("dev", "test", "holdout"):
        path = ROOT / "results" / f"luna-final-v21-{split}-single.jsonl"
        for line in path.read_bytes().splitlines():
            record = json.loads(line)
            if record["id"].startswith("M"):
                records.append([split, record])
    if digest([bank, records]) != ARCHIVE:
        raise ValueError("冻结题集或采集记录已变更")
    rows = {record["id"]: (split, record) for split, record in records}
    if len(rows) != len(records) or len(bank) != len(rows) or len(rows) != 40:
        raise ValueError("历史用例不完整")
    for item in bank:
        split, record = rows[item["id"]]
        if (record["input_hash"] != digest(item["input"]) or record["schema_hash"] != digest(SCHEMA)
                or item["split"] != split or record["mode"] != "MODEL"):
            raise ValueError("历史响应与输入、契约不一致")
        yield dict(id=item["id"], split="regression", label=f"v21 真实原答 · {item['skill']}",
                   text=item["input"]["text"], answer=record["prediction"], expect=item["expect"])
