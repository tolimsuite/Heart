"""V3 hybrid recall scoring helpers (BM25 + vector fusion)."""

from __future__ import annotations

import math
from collections import Counter
from typing import Mapping, Sequence

from app.domain.text import tokenize


def bm25_scores(
    query: str,
    documents: Sequence[str],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    """BM25 score for each document against the query (0.0 for no overlap)."""

    query_tokens = [token for token in tokenize(query or "")]
    if not query_tokens or not documents:
        return [0.0 for _ in documents]
    query_terms = set(query_tokens)
    tokenized = [tokenize(document or "") for document in documents]
    total_docs = len(tokenized)
    avg_length = sum(len(tokens) for tokens in tokenized) / max(1, total_docs)
    document_frequency: Counter[str] = Counter()
    for tokens in tokenized:
        for term in set(tokens) & query_terms:
            document_frequency[term] += 1
    idf = {
        term: math.log(
            1.0
            + (total_docs - document_frequency.get(term, 0) + 0.5)
            / (document_frequency.get(term, 0) + 0.5)
        )
        for term in query_terms
    }
    scores: list[float] = []
    query_counts = Counter(query_tokens)
    for tokens in tokenized:
        length = len(tokens)
        if length == 0:
            scores.append(0.0)
            continue
        counts = Counter(tokens)
        score = 0.0
        for term, term_frequency in counts.items():
            if term not in query_terms:
                continue
            denominator = term_frequency + k1 * (
                1.0 - b + b * length / max(1e-9, avg_length)
            )
            score += (
                idf[term]
                * (term_frequency * (k1 + 1.0) / denominator)
                * max(1.0, float(query_counts[term]))
            )
        scores.append(round(score, 6))
    return scores


def normalize_scores(scores: Mapping[str, float]) -> dict[str, float]:
    if not scores:
        return {}
    positive = [float(value) for value in scores.values() if value and value > 0]
    maximum = max(positive) if positive else 0.0
    if maximum <= 0:
        return {key: 0.0 for key in scores}
    return {
        key: max(0.0, min(1.0, float(value or 0.0) / maximum))
        for key, value in scores.items()
    }


def fuse_hybrid_score(
    keyword_score: float, vector_score: float, importance: float = 0.5
) -> float:
    """Legacy V1 fusion weights plus a small importance tiebreaker."""

    keyword = max(0.0, min(1.0, float(keyword_score or 0.0)))
    vector = max(0.0, min(1.0, float(vector_score or 0.0)))
    if keyword > 0 and vector > 0:
        fused = 0.45 * keyword + 0.55 * vector + 0.05 * min(keyword, vector)
    elif keyword > 0:
        fused = keyword
    else:
        fused = vector
    fused = _clamp(fused + 0.02 * max(0.0, min(1.0, float(importance or 0.0))))
    return round(_clamp(fused), 4)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[str]], *, k: int = 60
) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item_id in enumerate(ranking, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    return scores


__all__ = [
    "bm25_scores",
    "fuse_hybrid_score",
    "normalize_scores",
    "reciprocal_rank_fusion",
]
