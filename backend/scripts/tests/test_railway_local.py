"""Legacy entrypoints must delegate instead of inventing another configuration path."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import railway_local


class LocalLauncherTest(unittest.TestCase):
    def test_start_uses_the_shared_launcher(self):
        with patch.object(sys, "argv", ["railway_local.py"]), patch.object(railway_local.subprocess, "call", return_value=0) as invoke:
            self.assertEqual(railway_local.main(), 0)
        command = invoke.call_args.args[0]
        self.assertTrue(command[1].endswith("tools/devctl"))
        self.assertEqual(command[-3:], ["start", "--services", "ticketing,frontend"])
        self.assertNotIn("--spring.cloud.nacos.config.enabled=false", command)

    def test_stop_uses_the_same_registry(self):
        with patch.object(sys, "argv", ["railway_local.py", "--stop"]), patch.object(railway_local.subprocess, "call", return_value=0) as invoke:
            railway_local.main()
        self.assertEqual(invoke.call_args.args[0][-3], "stop")
