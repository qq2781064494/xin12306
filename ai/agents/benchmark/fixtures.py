"""仅为离线脚本和固定替身编码当前协议，不导入题号、答案或运行中的真实模型回复。"""

from travel.interpret import QUESTIONS


def slot_reply(legacy, text):
    slots = {key: dict(state="ABSENT", value=None, quote="") for key in QUESTIONS}
    for item in legacy["items"]:
        key, value = item["field"], item["value"]
        # 非法字段仍带到输出让线上 Schema 拒绝，不能在测试装配时悄悄修好坏答复。
        if key in ("transfer", "prefer_late"):
            value = {"true": True, "false": False}.get(str(value).lower(), value)
        elif key in ("solo_wait", "accompanied_wait", "min_transfer"):
            try:
                value = int(value)
            except (TypeError, ValueError):
                pass
        slots[key] = dict(state="VALUE", value=value, quote=item["quote"])
    for key in legacy["unclear"]:
        slots[key] = dict(state="UNCLEAR", value=None, quote=text)
    return dict(slots=slots)
