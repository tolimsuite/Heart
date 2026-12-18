from __future__ import annotations

import re
from collections import Counter
from typing import Any


_ENGLISH_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_SENTENCE_PUNCT_RE = re.compile(r"[。！？.!?；;，,]")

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


def _tokenize(text: str) -> list[str]:
    normalized = (text or "").strip().lower()
    if not normalized:
        return []
    tokens = _ENGLISH_TOKEN_RE.findall(normalized)
    tokens.extend(_CJK_CHAR_RE.findall(normalized))
    for block in _CJK_BLOCK_RE.findall(normalized):
        tokens.extend(block[index : index + 2] for index in range(len(block) - 1))
    return tokens


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


class QualityScorer:
    """Heuristic 0-1 quality score for memory candidates.

    The score blends length, lexical diversity (information density),
    informative keyword coverage and sentence structure, then applies a
    penalty for repeated n-grams so duplicate/boilerplate text cannot score 1.
    """

    def score(self, text: str, metadata: dict[str, Any] | None = None) -> float:
        content = (text or "").strip()
        if not content:
            return 0.0
        if not re.search(r"[\w\u4e00-\u9fff]", content, re.UNICODE):
            return 0.0

        length = len(content)
        tokens = _tokenize(content)
        if not tokens:
            return 0.05

        length_score = min(1.0, length / 80.0)
        unique_ratio = len(set(tokens)) / len(tokens)
        density_score = min(1.0, unique_ratio / 0.72)

        keywords = {
            token
            for token in tokens
            if token not in _STOPWORDS and len(token) > 1
        }
        keyword_score = min(1.0, len(keywords) / 15.0)

        if len(tokens) >= 8:
            ngrams = [tuple(tokens[index : index + 4]) for index in range(len(tokens) - 3)]
            repeated_ratio = 1.0 - len(set(ngrams)) / len(ngrams)
        else:
            repeated_ratio = max(0.0, 1.0 - unique_ratio)
        repetition_penalty = min(0.30, repeated_ratio * 0.65)

        punctuation_hits = len(_SENTENCE_PUNCT_RE.findall(content))
        structure_score = min(1.0, punctuation_hits / 4.0)
        if length > 60 and structure_score == 0:
            structure_score = 0.25

        raw = (
            0.10
            + 0.25 * length_score
            + 0.25 * density_score
            + 0.22 * keyword_score
            + 0.08 * structure_score
            - repetition_penalty
        )

        if length < 10:
            raw *= 0.35
        elif length < 20:
            raw *= 0.70

        if metadata:
            hint = metadata.get("quality_score", metadata.get("quality"))
            try:
                if hint is not None:
                    hint_value = _clamp(float(hint))
                    raw = raw * 0.85 + hint_value * 0.15
            except (TypeError, ValueError):
                pass
            if metadata.get("user_confirmed") or metadata.get("verified"):
                raw += 0.03

        return round(_clamp(raw), 4)
