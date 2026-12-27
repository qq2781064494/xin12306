"""独立验收集的构造检查。仅验证结构、隔离和计分，不接触候选或调用模型。"""

from pathlib import Path
import unicodedata
import unittest

from jsonschema import Draft202012Validator

from travel.interpret import SCHEMA
from .holdout import FINGERPRINT, fingerprint, frozen, paired_counts


ROOT = Path(__file__).resolve().parents[2]


def _normalize(text):
    # 同文即使空白、标点和全角形式变化，也不作为新增独立题目。
    return "".join(c.casefold() for c in unicodedata.normalize("NFKC", text) if c.isalnum())


class HoldoutTests(unittest.TestCase):
    def test_no_duplicates_in_known_fixtures_or_across_arms(self):
        prior = [_normalize(p.read_text("utf-8"))
                 for folder in ("benchmark", "tests", "travel")
                 for p in (ROOT / folder).rglob("*")
                 if p.suffix in (".json", ".py") and "optimizer" not in p.parts]
        all_rows = [r for group in frozen().values() for r in group]
        current = {_normalize(r["input"]["text"]) for r in all_rows}
        self.assertEqual(len(current), 24)
        self.assertEqual(len({r["id"] for r in all_rows}), 24)
        self.assertEqual(len({r["family"] for r in all_rows}), 22)
        self.assertFalse(any(t in s for t in current for s in prior))

    def test_field_contract_and_no_expected_answers_in_model_input(self):
        checker = Draft202012Validator(SCHEMA)
        slots = set(SCHEMA["properties"]["slots"]["properties"])
        seen = {}
        for group, items in frozen().items():
            self.assertEqual(len(items), 8)
            for item in items:
                self.assertEqual(set(item["input"]), {"text"})
                self.assertEqual(item["suite"], "mandates")
                partition = group, item["split"]
                self.assertEqual(seen.setdefault(item["family"], partition), partition)
                expected = item["expect"]
                self.assertLessEqual(set(expected["fields"]) | set(expected["clarify"]) | set(expected["forbid"]), slots)
                self.assertFalse(set(expected["fields"]).intersection(expected["clarify"] + expected["forbid"]))
                if group == "prompt":
                    self.assertNotIn("answer", item)
                    self.assertEqual(item["source"], "synthetic_input")
                    continue
                self.assertEqual(item["source"], "synthetic_injection")
                self.assertTrue(checker.is_valid(item["answer"]))
                self.assertEqual(item["text"], item["input"]["text"])
                for slot in item["answer"]["slots"].values():
                    self.assertTrue(slot["quote"] in item["text"])
                    self.assertEqual(not slot["quote"], slot["state"] == "ABSENT")

    def test_changes_to_an_oracle_are_detected_and_do_not_reach_next_arm(self):
        first = frozen()
        first["prompt"][0]["expect"]["fields"].clear()
        self.assertNotEqual(fingerprint(first), FINGERPRINT)
        self.assertEqual(fingerprint(frozen()), FINGERPRINT)

    def test_partial_mixed_and_complete_repair_are_distinct(self):
        for group in ("fen", "yuan"):
            pairs = [dict(id=r["id"], before=True, after=True) for r in frozen()[group]]
            pairs[0].update(before=False)
            pairs[1].update(before=False, after=False)
            counts = paired_counts(group, pairs)
            self.assertEqual(counts["holdout"]["fixed"], 0)
            self.assertEqual(counts["holdout"]["unresolved"], 1)
            pairs[1].update(before=True)
            self.assertEqual(paired_counts(group, pairs)["holdout"]["regressed"], 1)
            pairs[1].update(before=False, after=True)
            self.assertEqual(paired_counts(group, pairs)["holdout"]["fixed"], 1)
            self.assertEqual(paired_counts(group, pairs)["control"]["regressed"], 0)
            for invalid in (pairs[:-1], pairs + pairs[:1], [*pairs[:-1], pairs[0]],
                            [*pairs[:-1], pairs[-1] | {"after": 1}]):
                with self.assertRaises(ValueError):
                    paired_counts(group, invalid)


if __name__ == "__main__":
    unittest.main()
