"""环境模板安全性测试。"""

from pathlib import Path

import yaml


def test_env_example_does_not_contain_real_secret():
    """测试实际加载的配置样例只允许固定的假密钥。"""
    # 与 conftest.py 的默认路径一致，避免读取个人环境或失效的 .env 示例。
    fixture = Path(__file__).resolve().parents[3] / "config/fixtures/memo.yaml"
    settings = yaml.safe_load(fixture.read_text(encoding="utf-8"))["memo.settings"]
    assert settings["OPENAI_API_KEY"] == "test-only-key"
    assert settings["EMBEDDING_API_KEY"] == "test-only-key"
