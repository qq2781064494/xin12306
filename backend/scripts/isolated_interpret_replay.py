"""仅本轮浏览器回归使用已保存的合成模型原答，不发起任何新的模型请求。"""

import json
from pathlib import Path


class RecordedInterpretation:
    provider = "recorded"
    model = "Codex 记录回放（本次未调用模型）"

    def __init__(self, path):
        source = Path(path).resolve()
        if not source.is_relative_to(Path.cwd().parent):
            raise ValueError("record must belong to the owned temporary stack")
        self.packet = json.loads(source.read_text(encoding="utf-8"))

    async def complete(self, system, payload, schema):
        from travel.interpret import PROMPT, SCHEMA
        from travel.providers import ModelError, ModelReply
        if system != PROMPT or schema != SCHEMA or payload != self.packet["input"]:
            raise ModelError("UNSAFE_INPUT")
        try:
            # 首次await之前占用名额；重启也不重复回放，更不能把规则规划伪装成模型答复。
            with (Path.cwd() / "interpret-replay-used.json").open("x", encoding="utf-8") as marker:
                json.dump(dict(replay_calls=1, new_model_calls=0, source_hash=self.packet["source_hash"]), marker)
        except FileExistsError:
            raise ModelError("BUDGET") from None
        return ModelReply(json.dumps(self.packet["prediction"], ensure_ascii=False))
