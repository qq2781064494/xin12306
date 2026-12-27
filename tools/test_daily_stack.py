"""离线验证日常进程管理边界。禁止调用真实 launchctl、信号、监听或项目服务。"""

from pathlib import Path
import json
import os
import plistlib
import stat
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from tools import daily_stack as stack


class StackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.root = root
        self.enterContext(patch.multiple(stack, ROOT=root, PRIVATE=root / "runtime/daily/stack",
                                          PYTHON=root / ".venv/bin/python", LOGIN=root / "Library/LaunchAgents",
                                          SCRIPT=root / "tools/daily_stack.py"))
        # 即使被测代码回退为错误实现，也不允许测试真正操作用户的进程、服务或端口。
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("禁止真实启动")))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("禁止真实端口访问")))
        self.enterContext(patch("os.kill", side_effect=AssertionError("禁止真实信号")))
        self.ctrl = self.enterContext(patch.object(stack, "control", side_effect=AssertionError("禁止真实 launchctl")))
        self.bins = {name: root / "bin" / name for name in ("node", "java", "codex")}
        self.apps = [stack.Service(name, root / "gprsi") for name in stack.PORTS]
        self.one = self.apps[0]
        stack.private_dir()

    def test_launch_agents_have_isolated_commands_and_sanitized_log(self):
        with patch.dict(os.environ, {"API_SECRET": "private-value", "HTTPS_PROXY": "private-value"}):
            env = stack.environment(self.bins)
        self.assertEqual(len({app.label for app in self.apps}), 4)
        for service in self.apps:
            doc = service.definition(env)
            self.assertTrue(doc["KeepAlive"] and doc["RunAtLoad"])
            self.assertGreaterEqual(doc["ThrottleInterval"], 10)
            self.assertTrue(Path(doc["ProgramArguments"][0]).is_absolute())
            self.assertTrue(Path(doc["WorkingDirectory"]).is_absolute())
            self.assertNotIn(b"private-value", plistlib.dumps(doc))
            self.assertEqual(doc["Umask"], 0o077)
            self.assertTrue(Path(service.command(self.bins)[0]).is_absolute())
        service.log(stack.classify("Error: token private-value"))
        path = stack.PRIVATE / (service.label + ".log")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn("private-value", path.read_text())
        self.assertEqual(self.apps[2].command(self.bins)[-2:], ["-m", "travel.daily"])
        self.assertEqual(self.apps[2].cwd, self.root / "ai/agents")

    def test_foreign_login_item_and_symlink_are_not_managed(self):
        stack.LOGIN.mkdir(parents=True)
        app = self.one
        foreign = plistlib.dumps({"Label": app.label, "ProgramArguments": ["/bin/other"]})
        stack.write_new(app.plist, foreign)
        with self.assertRaises(stack.Refuse):
            stack.stop(app, uninstall=True)
        self.assertEqual(app.plist.read_bytes(), foreign)
        app.plist.unlink()
        app.plist.symlink_to(self.root / "absent")
        with self.assertRaises(stack.Refuse):
            stack.installed(app)
        self.ctrl.assert_not_called()

    def test_stale_pid_and_foreign_listener_refused(self):
        app = self.one
        stack.write_new(app.receipt, json.dumps(dict(label=app.label, pid=129, nonce="a" * 32)).encode())
        with patch("os.getpgid", return_value=129), patch("subprocess.run", return_value=Mock(
                returncode=0, stdout=f"{os.getuid()} /usr/bin/unrelated")):
            with self.assertRaises(stack.Refuse):
                stack.stop(app)
            os.kill.assert_not_called()
        with patch("subprocess.run", side_effect=[
            Mock(returncode=0, stdout=f"p5432\nu{os.getuid()}\nn127.0.0.1:4765\n"),
            Mock(returncode=0, stdout=" 120 "),
        ]):
            with self.assertRaises(stack.Refuse):
                stack.listener(app, 129)

    def test_conflict_in_last_service_prevents_any_mutation(self):
        with (patch.object(stack, "tools", return_value=self.bins),
              patch.object(stack.Service, "preflight"), patch.object(stack, "start") as start,
              patch.object(stack, "free", side_effect=[True, True, True, False]), patch("builtins.print")):
            with self.assertRaises(stack.Refuse):
                stack.manage("install", self.apps)
            start.assert_not_called()
            self.ctrl.assert_not_called()

    def test_bootstrap_and_bootout_limited_to_user_and_label(self):
        app = self.one
        absent = Mock(returncode=113, stdout="", stderr="missing")
        present = Mock(returncode=0, stdout=f"path = {app.plist}\npid = 521\n")
        ok = Mock(returncode=0)
        self.ctrl.side_effect = [absent, ok, present, ok]
        with patch.object(stack, "wait_ready"):
            stack.start(app, True, stack.environment(self.bins))
        self.assertTrue(stack.installed(app))
        self.assertEqual(stat.S_IMODE(app.plist.stat().st_mode), 0o600)
        stack.stop(app, uninstall=True)
        self.assertFalse(app.plist.exists())
        self.assertEqual(self.ctrl.call_args_list, [
            call("print", app.target), call("bootstrap", stack.DOMAIN, str(app.plist)),
            call("print", app.target), call("bootout", app.target),
        ])

    def test_start_failure_only_rolls_back_fresh_instances(self):
        with (patch.object(stack, "tools", return_value=self.bins), patch.object(stack.Service, "preflight"),
              patch.object(stack, "free", return_value=True), patch.object(stack, "stop") as stop,
              patch.object(stack, "start", side_effect=[False, True, stack.Refuse("启动失败")]),
              patch("builtins.print")):
            with self.assertRaises(stack.Refuse):
                stack.manage("start", self.apps)
            stop.assert_called_once_with(self.apps[1], uninstall=False)


if __name__ == "__main__":
    unittest.main()
