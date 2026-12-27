"""O2 双单位执行回归：不调用模型，实际对照旧版 P1 回执及补丁应用结果。"""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from benchmark.rsi.__main__ import replay
from benchmark.rsi.cases import ROOT
from benchmark.rsi.proposal import validator

from .candidates import propose
from .dispatch import dispatch


def _feedback(unit, cents, raw=None):
    return dict(schema=1, strategy="explicit_" + unit, problem="budget_missing" if raw is None else "budget_scale",
                evidence=dict(unit=unit, cents=cents), saved_budget=cents, raw_budget=raw, checked_budget=raw)


def _request():
    # 故意使用元在前的顺序；不能依据执行器的内部排序交换回执。
    return dict(schema=1, action="explicit_money", inputs=[_feedback("yuan", 12713), _feedback("fen", 6533, 653300)])


class DispatchTest(unittest.TestCase):
    def test_ordered_strict_p1_trials_and_single_patch(self):
        request = _request()
        path = ROOT / "travel/interpret.py"
        original = path.read_bytes()
        before = [replay(item) for item in request["inputs"]]
        with patch("benchmark.optimizer.dispatch.propose", wraps=propose) as call:
            report = dispatch(request)
        call.assert_called_once_with(original.decode("utf-8"), "explicit_money")
        self.assertEqual(set(report), {"schema", "action", "results"})
        self.assertEqual(report["action"], "explicit_money")
        self.assertEqual(len(report["results"]), 2)
        for old, new in zip(before, report["results"], strict=True):
            self.assertEqual(set(old), set(new))
            self.assertEqual(new["suite_hash"], old["suite_hash"])
            self.assertEqual(new["baseline_hash"], old["baseline_hash"])
            self.assertEqual(len(new["rows"]), 57)
            self.assertFalse(new["rows"][0]["before"])
            self.assertTrue(new["rows"][0]["after"])
            for old_case, case in zip(old["rows"], new["rows"], strict=True):
                self.assertEqual(set(case), set(old_case))
                for key in ("id", "split", "label", "expected", "before", "baseline"):
                    self.assertEqual(old_case[key], case[key])
                if case["split"] != "regression" or case["before"]:
                    self.assertTrue(case["after"])
        first, second = report["results"]
        for key in ("patch", "baseline_hash", "candidate_hash"):
            self.assertEqual(first[key], second[key])
        # 同一原始历史集必须得到同一结果。不能靠不同反馈重复累计为新任务。
        history = lambda row: [case for case in row["rows"] if case["split"] == "regression"]
        self.assertEqual(len(history(first)), 40)
        self.assertEqual(history(first), history(second))
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "ai/agents/travel/interpret.py"
            dest.parent.mkdir(parents=True)
            dest.write_bytes(original)
            subprocess.run(["patch", "-p1"], cwd=directory, input=first["patch"], text=True,
                           check=True, capture_output=True)
            self.assertEqual(sha256(dest.read_bytes()).hexdigest(), first["candidate_hash"])
            validator(dest.read_text("utf-8"))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual([replay(item) for item in request["inputs"]], before)

    def test_empty_duplicated_mixed_or_injected_requests_rejected(self):
        request = _request()
        a, b = request["inputs"]
        for invalid in (dict(schema=True), dict(action="explicit_fen"), dict(path="unexpected"),
                        dict(inputs=[]), dict(inputs=[a]), dict(inputs=[a, b, a]),
                        dict(inputs=[a, a]), dict(inputs=[a, _feedback("yuan", 122)]),
                        dict(inputs=[a, b | {"raw_budget": False}]),
                        dict(inputs=[a, b | {"strategy": "explicit_yuan"}]),
                        dict(inputs=[a | {"saved_budget": 0}, b]),
                        dict(inputs=[a, b | {"command": "unexpected"}])):
            with self.subTest(keys=list(invalid)), self.assertRaises(ValueError):
                dispatch(request | invalid)
        # 元原文与模型结果冲突时，原程序已经拒绝；不能冒充此前已放行的百倍错误。
        with self.assertRaisesRegex(ValueError, "无法复现"):
            dispatch(request | dict(inputs=[b, _feedback("yuan", 1981, 198100)]))

    def test_cli_and_duplicate_json_keys(self):
        args = [sys.executable, "-B", "-m", "benchmark.optimizer.dispatch"]
        raw = json.dumps(_request())
        ok = subprocess.run(args, cwd=ROOT, input=raw, text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(ok.stdout), dispatch(_request()))
        bad = subprocess.run(args, cwd=ROOT, input='{"action":"hidden",' + raw[1:], text=True, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(bad.stdout, "")
        self.assertNotIn("hidden", bad.stderr)
