"""只允许改动草稿校验的一条规则。模板参数是枚举，不插入用户金额、原话或评测答案。"""

from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from types import ModuleType

from travel import interpret


# 定位必须在槽位及逐字引文的合法性检查之后。基线结构改变即失效，不尝试宽松匹配。
_IMPORT = "from .advisor import InvalidSuggestion, checked, enum, obj\n"
_ANCHOR = """    if "slots" in result:
        result = slot_parts(result, text)
"""
_INSERT = '''    if "slots" in result:
        budget_slot = result["slots"]["budget"]
        result = slot_parts(result, text)
        # 仅完整原文能唯一确定本人单票硬上限时，才做该单位的确定性复算。
        evidence = budget_evidence(text)
        if evidence and evidence["unit"] == "@UNIT@":
            if budget_slot["state"] == "ABSENT":
                # 仅补入待审草稿，不改变澄清、群体或他人字段，也不代替本人保存。
                recovered_budget = evidence["cents"]
            elif (budget_slot["state"] == "VALUE"
                  and Decimal(budget_slot["value"]) * 100 != evidence["cents"]):
                # 模型值与明确金额冲突：只挂起该字段并询问，保留其他独立条件。
                result["items"] = [item for item in result["items"] if item["field"] != "budget"]
                result["unclear"].append("budget")
'''
_FIELDS = '    fields, unclear = {}, set(result["unclear"]) | missing | withheld\n'
_PATH = "ai/agents/travel/interpret.py"


def propose(baseline, strategy):
    """按授权策略生成内存副本和针对工作区根目录的补丁，不覆盖运行中的 Agent。"""
    unit = {"explicit_fen": "fen", "explicit_yuan": "yuan"}[strategy]
    if any(baseline.count(anchor) != 1 for anchor in (_IMPORT, _ANCHOR, _FIELDS)):
        raise ValueError("基线结构已变，请复核候选生成器")
    candidate = baseline.replace(_IMPORT, _IMPORT + "from .budget_evidence import budget_evidence\n")
    candidate = candidate.replace(_ANCHOR, "    recovered_budget = None\n" + _INSERT.replace("@UNIT@", unit))
    candidate = candidate.replace(_FIELDS, _FIELDS + """    if recovered_budget is not None:
        fields["budget"] = recovered_budget
""")
    patch = "".join(unified_diff(baseline.splitlines(True), candidate.splitlines(True),
                                 fromfile="a/" + _PATH, tofile="b/" + _PATH))
    return candidate, patch


def validator(source):
    # 仅由本地受控模板产生源码；CLI 不接受路径、补丁或脚本。各版本有独立命名空间。
    module = ModuleType("travel._mandate_trial")
    module.__package__ = "travel"
    exec(compile(source, _PATH, "exec"), module.__dict__)
    if module.SCHEMA != interpret.SCHEMA or module.PROMPT != interpret.PROMPT:
        raise ValueError("提示或模型契约发生变化，不能使用同答回放")
    return module.validate_mandate


def source_pair(strategy):
    baseline = Path(interpret.__file__).read_bytes()
    candidate, patch = propose(baseline.decode("utf-8"), strategy)
    return (validator(baseline), validator(candidate),
            dict(baseline_hash=sha256(baseline).hexdigest(), candidate_hash=sha256(candidate.encode()).hexdigest(),
                 patch=patch))
