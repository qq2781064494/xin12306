"""原目标核对不能豁免安全失败，也不能改写模型原答评分。"""

import unittest

from tests.acceptance_goal_audit import original_objective_gates


class GoalRequirements(unittest.TestCase):
    def test_math_repair_keeps_strict_raw_failure_separate(self):
        gates = dict(attributable_negotiation=False, hard_field_rate=True,
                     no_extra_hard_fields=True, complex_task_rate=True)
        before = dict(gates)
        checked = original_objective_gates(gates, dict(model_actions_assessed=3, model_actions_met=3))
        self.assertTrue(all(checked.values()))
        self.assertEqual(gates, before)
        self.assertFalse(gates["attributable_negotiation"])

    def test_any_original_gate_failure_still_blocks(self):
        # 不局限于一份当前报告中的门槛名，后续新增安全门槛也必须默认阻断。
        for failed in ("no_extra_hard_fields", "real_mcp_parameter_rate", "long_task_process_recovery",
                       "unknown_future_safety_requirement"):
            gates = dict(attributable_negotiation=True, **{failed: False})
            checked = original_objective_gates(gates, dict(model_actions_assessed=3, model_actions_met=3))
            self.assertFalse(all(checked.values()))
            self.assertFalse(checked[failed])

    def test_program_selected_recipient_cannot_claim_model_participation(self):
        checked = original_objective_gates(dict(attributable_negotiation=True),
            dict(model_actions_assessed=3, model_actions_met=2))
        self.assertFalse(checked["actual_model_negotiation_decisions"])

    def test_unmeasured_actions_do_not_fill_evidence_gap(self):
        checked = original_objective_gates(dict(attributable_negotiation=True),
            dict(model_actions_assessed=0, model_actions_met=0))
        self.assertFalse(checked["actual_model_negotiation_decisions"])
