"""测试公共初始化：注入最小环境变量并修正导入路径。"""

import os
import sys
from pathlib import Path



ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Unit tests must never load personal credentials or contact the real config service.
os.environ.setdefault("XIN_CONFIG_FILE", str(ROOT.parents[1] / "config/fixtures/memo.yaml"))

os.environ.setdefault("DATABASE_URL", "mysql+asyncmy://root:pass@localhost:3306/memo")
os.environ.setdefault("ALEMBIC_DATABASE_URL", "mysql+pymysql://root:pass@localhost:3306/memo")
os.environ.setdefault("REDIS_URL", "redis://:pass@localhost:6379/0")
os.environ.setdefault("OPENAI_API_KEY", "test-deepseek-key")
os.environ.setdefault("EMBEDDING_API_KEY", "test-embedding-key")
