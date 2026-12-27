"""只识别可匿名回放、主体与单位均明确的本人单票上限，不替代线上提取。"""

from decimal import Decimal
import re


# 整句白名单而非局部命中，避免改口、群体条件、时间或第二笔金额成为错误标签。
_EXPLICIT = re.compile(
    r"(?:报销系统以分记\s*[,，]\s*)?(?:(?:给)?我(?:的)?(?:单程)?车票(?:预算|额度)"
    r"(?:上限(?:是|为)|不得超过)|我这张票最多花)"
    r"\s*([0-9]{1,8}(?:\.[0-9]{1,2})?)\s*(元|分)(?:[。.]?\s*|[,，。.]\s*只选(?:软卧|硬卧|一等座|二等座|硬座)[。.]?)"
)


def budget_evidence(text):
    """返回可以直接与保存结果核对的整数分；证据不足就不产出。"""
    match = _EXPLICIT.fullmatch(text.strip())
    if not match:
        return None
    amount, unit = match.groups()
    if (unit == "分" and "." in amount) or (text.strip().startswith("报销系统以分记") and unit != "分"):
        return None
    cents = int(Decimal(amount) * (100 if unit == "元" else 1))
    if not 0 <= cents <= 10_000_000:
        return None
    return {"unit": "fen" if unit == "分" else "yuan", "cents": cents}
