"""以真实历史原答验证改进和退化；这里不调用模型、不更新业务基线。"""

from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
import unittest

from benchmark.rsi.__main__ import evaluate, replay
from benchmark.rsi.cases import challenge, target
from benchmark.rsi.proposal import propose, validator
from travel import interpret


def correction(cents=4651, raw=None, unit="fen"):
    return dict(schema=1, problem="budget_scale" if raw is not None else "budget_missing",
                evidence=dict(unit=unit, cents=cents), raw_budget=raw, checked_budget=raw,
                saved_budget=cents, strategy="explicit_" + unit)


class ReplayTest(unittest.TestCase):
    def test_original_responses_and_applicable_patch(self):
        original = Path(interpret.__file__).read_bytes()
        report = replay(correction())
        self.assertEqual(report["baseline_hash"], sha256(original).hexdigest())
        self.assertNotIn("4651", report["patch"])
        cases = {row["id"]: row for row in report["rows"]}
        self.assertTrue(cases["feedback"]["after"])
        self.assertFalse(cases["feedback"]["before"])
        regressions = {key for key, row in cases.items() if row["split"] == "regression"}
        self.assertEqual(regressions, {f"M{n:03}" for n in range(1, 41)})
        # 历史模型遗漏不等于本次模型实测；保留本实验范围以外的真实失败。
        self.assertFalse(cases["M012"]["before"])
        self.assertTrue(cases["M012"]["after"])
        self.assertEqual([key for key, row in cases.items() if not row["after"]], ["M025"])
        self.assertEqual(sum(row["split"] == "holdout" for row in cases.values()), 5)

        # 将实际交付的 diff 应用于临时副本，不用生成器内部的候选字符串证明可应用。
        with tempfile.TemporaryDirectory() as workspace:
            path = Path(workspace) / "ai/agents/travel/interpret.py"
            path.parent.mkdir(parents=True)
            path.write_bytes(original)
            subprocess.run(["patch", "-p1"], input=report["patch"], text=True, check=True,
                           cwd=workspace, capture_output=True)
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), report["candidate_hash"])
        self.assertEqual(Path(interpret.__file__).read_bytes(), original)

    def test_scale_warns_and_keeps_seat(self):
        payload = correction(cents=3900, raw=390000)
        report = replay(payload)
        rows = {row["id"]: row for row in report["rows"]}
        self.assertEqual(rows["feedback"]["baseline"], "预算 390000 分")
        self.assertEqual(rows["feedback"]["candidate"], "未填预算；须确认 budget")
        self.assertEqual(rows["conflict"]["candidate"], "未填预算；席别 2；须确认 budget")

    def test_wrong_strategy_and_inconsistent_outcome_do_not_run(self):
        sample = correction()
        for change in (dict(saved_budget=11), dict(strategy="explicit_yuan"), dict(raw_budget=False),
                       dict(checked_budget=0), dict(caller_source="print(1)"), dict(problem="budget_scale")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                target(sample | change)
        # 完整“元”引文中的百倍冲突原本就会拦截，不能将无法复现的放行计为新收益。
        with self.assertRaisesRegex(ValueError, "无法复现"):
            replay(correction(cents=1527, raw=152700, unit="yuan"))

    def test_unit_isolation_and_zero(self):
        report = replay(correction(0, unit="yuan"))
        rows = {row["id"]: row for row in report["rows"]}
        self.assertTrue(rows["feedback"]["after"])
        self.assertEqual(rows["feedback"]["candidate"], "预算 0 分")
        self.assertFalse(rows["M012"]["after"])

    def test_bad_candidate_is_visible_even_if_target_improves(self):
        # 故意让候选将所有正金额翻倍，不能只检查反馈题而漏掉原本正确的业务用例。
        source = Path(interpret.__file__).read_text("utf-8")
        proposal, _ = propose(source, "explicit_fen")
        broken = proposal.replace("return cents\n", "return cents * 2\n")
        base, altered = validator(source), validator(broken)
        fixed = evaluate(target(correction()), base, altered)
        self.assertTrue(fixed["after"])
        self.assertFalse(fixed["before"])
        results = [evaluate(item, base, altered) for item in challenge("fen")]
        self.assertTrue(any(row["before"] and not row["after"] for row in results))


if __name__ == "__main__":
    unittest.main()
