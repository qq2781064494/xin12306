"""历史兼容性检查的离线契约测试。冻结前仅验证清单与注入故障，不对真实归档判分。"""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from travel.common import digest
from travel.interpret import QUESTIONS

from . import archive_check as audit


class ArchiveCheckTests(unittest.TestCase):
    def test_manifest_is_metadata_only(self):
        with patch.object(audit, "propose", side_effect=AssertionError("查看清单不得生成候选")):
            info = audit.manifest()
        self.assertEqual(info["case_ids"], [f"U{i:03}" for i in range(1, 21)])
        self.assertEqual(info["mode"], "historical_same_response")
        self.assertEqual(set(info["files"]), {audit.BANK, audit.ANSWERS})
        for key in ("rows", "score", "results", "prediction", "input", "expect"):
            self.assertNotIn(key, info)

    def test_tamper_and_ambiguous_pairing_are_refused(self):
        original = (audit.ROOT / audit.BANK).read_bytes()
        bank = json.loads(original)
        rows = [json.loads(line) for line in (audit.ROOT / audit.ANSWERS).read_bytes().splitlines()]
        with patch.object(audit, "FILES", audit.FILES | {audit.BANK: "0" * 64}), self.assertRaises(ValueError):
            audit.manifest()
        for invalid in (rows[1:], [rows[1], *rows[1:]], [*rows[:-1], rows[0], rows[-1]]):
            with self.assertRaises(ValueError):
                audit._validate(bank, invalid)
        # 即使 summary 中的副本和首答行一起被改写，也必须检查当时的输入、来源和契约。
        for key in ("schema_hash", "contract_hash", "workflow_hash", "input_hash"):
            invalid = deepcopy(rows)
            invalid[0]["sample"][key] = invalid[-1]["results"][0]["sample"][key] = "f"*64
            with self.assertRaises(ValueError):
                audit._validate(bank, invalid)

    def test_all_arms_are_offline_and_private(self):
        # 用独立合成行隔离检查发布程序的调用边界及脱敏，不向候选模板提供参考答案。
        text = "我只坐硬座。"
        slots = {key: dict(state="ABSENT", value=None, quote="") for key in QUESTIONS}
        slots["seat_type"] = dict(state="VALUE", value="5", quote=text)
        item = dict(id="synthetic", input={"text": text},
                    expect={"fields": {"seat_type": "5"}, "clarify": [], "forbid": []})
        sample = dict(input_hash=digest(item["input"]), prediction={"slots": slots})
        with patch.object(audit, "_load", return_value=[(item, sample)]), \
                patch("travel.providers.ModelClient.complete", side_effect=AssertionError("禁止请求模型")), \
                patch("socket.socket", side_effect=AssertionError("禁止网络访问")):
            report = audit.replay()
        self.assertEqual(report["calls"], 0)
        arms = {"baseline", "explicit_fen", "explicit_yuan", "explicit_money"}
        self.assertEqual(set(report["hashes"]), arms)
        row, = report["rows"]
        self.assertTrue(all(row[name] for name in arms))
        self.assertEqual(set(row["output_hashes"]), arms)
        self.assertNotIn(text, json.dumps(report, ensure_ascii=False))
        self.assertNotIn("prediction", row)


if __name__ == "__main__":
    unittest.main()
