"""日常候选评测：只读固定用例，规则回放零调用，提示词对照最多 17 次首答。"""

import json
import sys

from .suites import manifest


def unique(pairs):
    # 重复键可能使请求中的“当前稳定版”被后一个同名字段替换，整批拒绝。
    payload = dict(pairs)
    if len(payload) != len(pairs):
        raise ValueError("重复参数")
    return payload


def main():
    if sys.argv[1:] == ["--manifest"]:
        result = manifest()
    elif len(sys.argv) == 1:
        from .trial import run
        result = run(json.load(sys.stdin, object_pairs_hook=unique))
    else:
        raise ValueError("无效参数")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, OSError, TypeError, RecursionError, SyntaxError):
        sys.exit("CONTINUOUS_INVALID_REQUEST_OR_EVIDENCE")
