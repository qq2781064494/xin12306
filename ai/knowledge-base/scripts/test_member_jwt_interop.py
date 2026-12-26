"""Functional interoperability with the existing Java member issuer, using test-only settings."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from kb_core import ROOT


class MemberJwtInteropTest(unittest.TestCase):
    def test_actual_java_issuer_is_accepted_by_python_without_losing_member_id(self):
        import jwt
        project = ROOT.parents[1]
        common = project / "backend/common/target/classes"
        hutool = Path.home() / ".m2/repository/cn/hutool/hutool-all/5.8.10/hutool-all-5.8.10.jar"
        bc = Path.home() / ".m2/repository/org/bouncycastle/bcprov-jdk15on/1.69/bcprov-jdk15on-1.69.jar"
        if not shutil.which("javac") or not (common / "com/wei/xin12306/common/util/JwtUtil.class").exists() or not hutool.exists():
            self.skipTest("Build backend/common and install its Java dependencies for issuer interoperability")
        secret = "isolated-member-interoperability-test-value"
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "MemberIssuerFixture.java"
            source.write_text('''import com.wei.xin12306.common.util.JwtUtil;
public class MemberIssuerFixture {
  public static void main(String[] args) {
    JwtUtil.configure(args[0]);
    System.out.print(JwtUtil.createToken(9007199254740993L, "fixture"));
  }
}
''')
            classpath = os.pathsep.join(map(str, (common, hutool, bc, folder)))
            subprocess.run(["javac", "-cp", classpath, str(source)], check=True, capture_output=True, timeout=30)
            result = subprocess.run(["java", "-cp", classpath, "MemberIssuerFixture", secret],
                check=True, capture_output=True, timeout=15)
            claims = jwt.decode(result.stdout.decode(), secret, algorithms=["HS256"])
            self.assertEqual(str(claims["id"]), "9007199254740993")
            self.assertGreater(claims["exp"], time.time())
            self.assertLess(claims["exp"] - time.time(), 86410)
