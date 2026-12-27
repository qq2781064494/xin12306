"""归档代码启动预检：真实子进程但不接模型、Docker、用户库或任何票务服务。"""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import isolated_ticketing_smoke as smoke
from isolated_ui_recovery_smoke import archive_source


class ArchiveStartup(unittest.TestCase):
    def test_archived_api_imports_from_verified_bundle_with_minimal_environment(self):
        # 采用真实启动器的白名单环境，归档源码与空SQLite均在本轮临时目录。
        with tempfile.TemporaryDirectory() as folder, ExitStack() as cleanup:
            root = Path(folder)
            cfg = archive_source(SimpleNamespace(root=root))
            service = smoke.Services(root, cleanup)
            with smoke.bound() as listener:
                port = listener.getsockname()[1]
            cfg.update(url="sqlite:///" + str(root / "unused.db"), vault=smoke.password(),
                       ticketing="http://127.0.0.1:1/mcp", booking=False, codex=False,
                       port=port, assertion=smoke.password())
            service.spawn("agent", [sys.executable, str(Path(smoke.__file__).resolve()), "--child", "api"], cfg)
            child = service.children["agent"]
            until = time.monotonic() + 15
            while time.monotonic() < until and child.poll() is None:
                if smoke.port_ready("http://127.0.0.1:" + str(port)):
                    marker = json.loads((root / "agent/source-version.json").read_text())
                    self.assertTrue(marker["archived_modules"])
                    self.assertEqual(marker["workflow_hash"], cfg["source_hash"])
                    return
                time.sleep(.05)
            # 仅本测试随机凭据及回环假地址。保留异常类别/栈以定位导入阶段失败。
            trace = (root / "agent/run.log").read_text(errors="replace")
            self.fail(trace[-3000:])


if __name__ == "__main__":
    unittest.main()
