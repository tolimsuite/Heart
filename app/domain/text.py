from __future__ import annotations

import re
from collections import Counter


_ENGLISH_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "was",
    "with",
    "我",
    "你",
    "他",
    "她",
    "它",
    "的",
    "了",
    "是",
    "在",
    "和",
    "与",
    "有",
    "就",
    "不",
    "也",
    "很",
    "这",
    "那",
    "吗",
    "呢",
    "啊",
    "吧",
}


def tokenize(text: str) -> list[str]:
    """Tokenize mixed Chinese/English text for keyword scoring and dedup."""

    normalized = (text or "").strip().lower()
    if not normalized:
        return []
    tokens = _ENGLISH_TOKEN_RE.findall(normalized)
    tokens.extend(_CJK_CHAR_RE.findall(normalized))
    for block in _CJK_BLOCK_RE.findall(normalized):
        tokens.extend(block[index : index + 2] for index in range(len(block) - 1))
    return tokens


def extract_keywords(text: str, limit: int = 20) -> list[str]:
    tokens = [
        token
        for token in tokenize(text)
        if token not in _STOPWORDS and len(token) > 1
    ]
    if not tokens:
        return []
    counts = Counter(tokens)
    return [token for token, _ in counts.most_common(max(1, limit))]
