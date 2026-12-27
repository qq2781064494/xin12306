"""把Agent自身复制到临时目录，验证没有Java/Memo/KB源目录时仍能协商并恢复。"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark.audit import workflow_hash


def main(output):
    base = Path(__file__).resolve().parents[1]
    selected = ["tests.test_application", "tests.test_negotiation", "tests.test_execution", "tests.test_planning"]
    report = dict(passed=False, model_calls=0, mode="ISOLATED_PACKAGE_WITH_CONTRACT_SUBSTITUTES",
                  workflow_hash=workflow_hash(), suites=selected)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as target:
        with tempfile.TemporaryDirectory(prefix="travel-package-") as directory:
            root = Path(directory)
            for name in ("travel", "benchmark", "tests"):
                # 复制本模块代码和隔离测试，不复制前端、其他模块、配置凭据或历史results。
                shutil.copytree(base / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            code = """import json,sys,unittest
from pathlib import Path
from benchmark.audit import workflow_hash
for name in ('backend','memo','knowledge-base','results','config'):
    assert not (Path.cwd()/name).exists()
suite=unittest.TestLoader().loadTestsFromNames(sys.argv[1:])
result=unittest.TextTestRunner(verbosity=0).run(suite)
unexpected=[m for m in sys.modules if m=='app' or m.startswith('app.') or m.startswith('kb_')]
print(json.dumps(dict(passed=result.wasSuccessful() and not unexpected,tests=result.testsRun,
    failures=len(result.failures),errors=len(result.errors),unexpected_modules=unexpected,
    workflow_hash=workflow_hash())))
sys.exit(0 if result.wasSuccessful() and not unexpected else 1)
"""
            env = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ}
            child = subprocess.run([sys.executable, "-B", "-c", code, *selected], cwd=root, env=env,
                                   capture_output=True, text=True, timeout=90)
            try:
                observed = json.loads(child.stdout.splitlines()[-1])
            except (ValueError, IndexError):
                observed = dict(passed=False, error="NO_STRUCTURED_RESULT")
            report.update(observed)
            report["passed"] = bool(child.returncode == 0 and observed["passed"]
                                    and observed.get("workflow_hash") == workflow_hash())
            report["other_source_directories_absent"] = True
        report["cleaned"] = not root.exists()
        target.write(json.dumps(report, ensure_ascii=False) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args().output)
