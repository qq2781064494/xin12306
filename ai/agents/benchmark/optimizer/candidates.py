"""固定金额动作白名单；只读取已有 P1 模板，不加载盲测输入、策略选择结果或用户数据。"""

from difflib import unified_diff

from benchmark.rsi.proposal import propose as propose_unit


MONEY_ACTIONS = ("explicit_fen", "explicit_yuan", "explicit_money")
_PATH = "ai/agents/travel/interpret.py"
_FEN = 'if evidence and evidence["unit"] == "fen":'
_YUAN = 'if evidence and evidence["unit"] == "yuan":'
_BOTH = 'if evidence and evidence["unit"] in ("fen", "yuan"):'


def propose(baseline, strategy):
    """与 P1 同签名，返回内存源码与可在业务仓库根目录应用的 unified diff。"""
    if strategy not in MONEY_ACTIONS:
        raise ValueError("未授权的金额候选")
    if strategy != "explicit_money":
        return propose_unit(baseline, strategy)

    # 仅当现有两个补丁除了单位判断完全相同，才可合并；不重复套用两次提取与补填逻辑。
    fen, _ = propose_unit(baseline, "explicit_fen")
    yuan, _ = propose_unit(baseline, "explicit_yuan")
    if (fen.count(_FEN) != 1 or yuan.count(_YUAN) != 1
            or fen.replace(_FEN, _YUAN) != yuan or _BOTH in baseline):
        raise ValueError("两个单单位模板已不等价，拒绝自动合并")
    candidate = fen.replace(_FEN, _BOTH)
    patch = "".join(unified_diff(baseline.splitlines(True), candidate.splitlines(True),
                                 fromfile="a/" + _PATH, tofile="b/" + _PATH))
    return candidate, patch
