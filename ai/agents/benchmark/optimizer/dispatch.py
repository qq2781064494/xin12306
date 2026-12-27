"""O2 下一轮受限执行器：同一内存补丁，分、元两份独立的 P1 验收回执，无网络或文件写入。"""

from hashlib import sha256
import json
import sys

from benchmark.rsi.__main__ import _run, evaluate
from benchmark.rsi.cases import ARCHIVE, ROOT, archive, challenge, target
from benchmark.rsi.proposal import validator
from travel.common import digest

from .candidates import propose


ACTION = "explicit_money"
# 和原 P1 的 suite_hash 保持逐字节一致：仅动作变为同一补丁，输入、评分器、分母不变。
RULES = ("travel/advisor.py", "travel/budget_evidence.py", "benchmark/score.py",
         "benchmark/rsi/cases.py", "benchmark/rsi/__main__.py")


def dispatch(payload):
    if (not isinstance(payload, dict) or set(payload) != {"schema", "action", "inputs"}
            or type(payload["schema"]) is not int or payload["schema"] != 1 or payload["action"] != ACTION
            or not isinstance(payload["inputs"], list) or len(payload["inputs"]) != 2):
        raise ValueError("仅允许两条不同单位的明确金额反馈")
    inputs = payload["inputs"]
    # 委托原 P1 接口核对字段白名单、整数分、模型原答、保存值、证据及原策略，禁止直接传代码。
    feedback = [target(row) for row in inputs]
    units = [row["evidence"]["unit"] for row in inputs]
    if set(units) != {"fen", "yuan"}:
        raise ValueError("必须分别包含一条分、一条元反馈")

    # 归档首答只读取并复核一次；共享样本不汇总成两倍独立证据。两份清单保留各自的留出题。
    history = list(archive())
    rules = [(name, (ROOT / name).read_text("utf-8")) for name in RULES]
    suites = [[item, *challenge(unit), *history] for item, unit in zip(feedback, units, strict=True)]
    hashes = [digest([ARCHIVE, suite, rules]) for suite in suites]
    baseline = (ROOT / "travel/interpret.py").read_bytes()
    source, patch = propose(baseline.decode("utf-8"), ACTION)
    old, new = validator(baseline.decode("utf-8")), validator(source)
    common = dict(schema=1, baseline_hash=sha256(baseline).hexdigest(),
                  candidate_hash=sha256(source.encode("utf-8")).hexdigest(), patch=patch)
    results = []
    for entry, suite, fingerprint in zip(inputs, suites, hashes, strict=True):
        # 沿用 P1 的可复现性检查；例如原校验已拦截的错误，不能声称为本轮修好。
        prior = _run(old, suite[0])
        if not prior or prior["fields"].get("budget") != entry["checked_budget"]:
            raise ValueError("脱敏语义还原无法复现校验后的输出")
        rows = [evaluate(case, old, new) for case in suite]
        if len(rows) != 57 or len({row["id"] for row in rows}) != 57:
            raise ValueError("原始回放集缺题或编号重复")
        results.append(dict(common, suite_hash=fingerprint, rows=rows))
    return dict(schema=1, action=ACTION, results=results)


def _strict_object(pairs):
    # JSON 同名键即使末项合法也拒绝，防止解析时覆盖早先的单位或动作。
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复参数")
    return obj


if __name__ == "__main__":
    try:
        if sys.argv[1:]:
            raise ValueError("不接收命令行参数")
        request = json.load(sys.stdin, object_pairs_hook=_strict_object)
        print(json.dumps(dispatch(request), ensure_ascii=False, allow_nan=False, separators=(",", ":")))
    except (ValueError, TypeError, OSError, KeyError, SyntaxError, RecursionError):
        # 失败整批拒绝，不泄露输入和本地路径，也不返回可以被误当成功的半份回执。
        sys.exit("OPTIMIZER_DISPATCH_INVALID_INPUT_OR_EVIDENCE")
