"""记录回放的输入和次数限制；不执行真实模型、不注册到正式API。"""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ai/agents"))
from isolated_interpret_replay import RecordedInterpretation
from travel.interpret import PROMPT, SCHEMA
from travel.providers import ModelError


class InterpretReplay(unittest.IsolatedAsyncioTestCase):
    async def test_exact_record_only_and_restart_does_not_grant_a_second_call(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            cwd = root / "api"
            cwd.mkdir()
            path = root / "record.json"
            path.write_text(json.dumps(dict(input={"text": "合成原话"}, prediction={"slots": {}}, source_hash="fixture")))
            with patch.object(Path, "cwd", return_value=cwd):
                instance = RecordedInterpretation(path)
                self.assertIn("回放", instance.model)
                with self.assertRaisesRegex(ModelError, "UNSAFE_INPUT"):
                    await instance.complete(PROMPT, {"text": "另一个输入"}, SCHEMA)
                reply = await instance.complete(PROMPT, {"text": "合成原话"}, SCHEMA)
                self.assertEqual(json.loads(reply.text), {"slots": {}})
                restarted = RecordedInterpretation(path)
                with self.assertRaisesRegex(ModelError, "BUDGET"):
                    await restarted.complete(PROMPT, {"text": "合成原话"}, SCHEMA)
                marker = json.loads((cwd / "interpret-replay-used.json").read_text())
                self.assertEqual((marker["replay_calls"], marker["new_model_calls"]), (1, 0))
