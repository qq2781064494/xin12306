"""登记当前同行仓库的正式反馈通道。仅首次运行需要，不读取或打印模型凭据。"""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def init():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gprsi", required=True, type=Path)
    path = parser.parse_args().gprsi.resolve()
    os.umask(0o077)
    cfg = ROOT / "config/local"
    cfg.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = cfg / "gprsi-live.json"
    key = cfg / "gprsi-assertion.key"
    if target.exists() or target.is_symlink():
        raise SystemExit("已有私有绑定，拒绝重复初始化")
    if key.exists() or key.is_symlink():
        raise SystemExit("已有同行断言文件，请核实原绑定")
    # 只交换文件路径。会员网关断言密钥不发到 GPRSI，正式通道不与演示共享。
    def invoke(*args):
        result = subprocess.run(["node", "dist/cli.js", "rsi", *args], cwd=path,
                                capture_output=True, text=True, timeout=40)
        if result.returncode:
            raise SystemExit("登记失败，请核对 GPRSI 构建与绑定状态：" + args[0])
        return json.loads(result.stdout)
    registration = invoke("bind", "--root", str(ROOT), "--prompts")
    data = invoke("enable-live", "--binding", registration["id"])
    with key.open("x") as handle:
        handle.write(secrets.token_hex(48) + "\n")
    with target.open("x") as handle:
        json.dump(data, handle, indent=2)
    print("已登记本机反馈和只读发布通道，绑定：" + registration["id"])


if __name__ == "__main__":
    init()
