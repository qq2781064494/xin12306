"""Source-bound lexical features for Chinese SAG2 expansion and local diversity."""

from __future__ import annotations

import logging
import re
import sys
import unicodedata
from collections import Counter
from functools import lru_cache

from kb_core import ROOT

STOPWORDS = set(
    "的 了 是 在 和 与 或 哪 什么 哪个 哪些 如何 怎么 为什么 是否 这 那 一个 一种 请 我 你 他 它 吗 呢 吧 地 得 "
    "旅客 铁路 企业 办理 规定 规程 下列 有关 情况 处理 以下 应当 可以 相关 使用 进行 时候 "
    "购买 购票 车票 网站 系统 订单 成功 根据 按照 依据 参照 遵循 "
    "the a an of in on at to for and or is are was were be by with from which what who how when "
    "where does do did that this it as follow follows apply applies according based".split()
)
LATIN_CODE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)+")
CONTENT = re.compile(r"[\w\u4e00-\u9fff]", re.UNICODE)


@lru_cache(maxsize=1)
def tokenizer():
    """Load one pinned tokenizer while leaving the default rules path dependency-free."""
    try:
        import jieba
    except ImportError:
        local = ROOT / "runtime/retrieval-deps"
        if local.is_dir():
            sys.path.insert(0, str(local))
        try:
            import jieba
        except ImportError as error:
            raise RuntimeError(
                "SAG2 lexical retrieval needs jieba==0.42.1. Install requirements-retrieval.txt "
                "into the Python environment or knowledge-base/runtime/retrieval-deps."
            ) from error
    jieba.setLogLevel(logging.WARNING)
    engine = jieba.Tokenizer()
    # Cache files are derived artifacts and must stay inside the knowledge workspace.
    cache = ROOT / "runtime/tokenizer-cache"
    cache.mkdir(parents=True, exist_ok=True)
    engine.tmp_dir = str(cache)
    engine.initialize()
    return engine


@lru_cache(maxsize=8192)
def lexical_terms(text: str) -> tuple[str, ...]:
    """Use real words and literal codes; never invent arbitrary four-to-six-character slices."""
    engine = tokenizer()
    normalized = unicodedata.normalize("NFKC", text).casefold()
    words = []
    for word in engine.cut(normalized, HMM=True):
        if not CONTENT.search(word) or word in STOPWORDS:
            continue
        if len(word) >= 2 or (word.isascii() and word.isalnum()):
            words.append(word)
        # Like the source implementation, search components must exist in the word dictionary.
        for length in (2, 3):
            if len(word) > length:
                words.extend(word[start:start + length] for start in range(len(word) - length + 1)
                             if engine.FREQ.get(word[start:start + length], 0) > 0
                             and word[start:start + length] not in STOPWORDS)
    words.extend(match.group().casefold() for match in LATIN_CODE.finditer(text))
    return tuple(words)


def feature_counts(text: str) -> Counter:
    """Share consistent source-derived features between term statistics and diversity."""
    return Counter(lexical_terms(text))
