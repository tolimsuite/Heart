"""V3 Reranker implementations: LocalReranker and lazy ApiReranker."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from app.core.config.settings import Settings
from app.domain.models.memory import MemoryItem, MemorySearchHit
from app.domain.ports.reranker import Reranker
from app.domain.text import tokenize
from app.infrastructure.status import DegradationTracker, safe_reason


def _clamp(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return max(0.0, min(1.0, number))


def _coerce_hit(candidate: Any) -> MemorySearchHit:
    if isinstance(candidate, MemorySearchHit):
        return candidate
    if isinstance(candidate, MemoryItem):
        return MemorySearchHit(
            memory=candidate, score=_clamp(getattr(candidate, "importance", 0.5))
        )
    if isinstance(candidate, dict):
        if isinstance(candidate.get("memory"), (dict, MemoryItem)):
            return MemorySearchHit.model_validate(candidate)
        score = candidate.get("score", candidate.get("importance", 0.0))
        memory = MemoryItem.model_validate(candidate)
        return MemorySearchHit(memory=memory, score=_clamp(score))
    memory = getattr(candidate, "memory", None)
    if memory is not None:
        return MemorySearchHit(
            memory=memory,
            score=_clamp(getattr(candidate, "score", 0.0)),
            rerank_score=getattr(candidate, "rerank_score", None),
            keyword_score=getattr(candidate, "keyword_score", None),
            vector_score=getattr(candidate, "vector_score", None),
        )
    raise TypeError(f"unsupported rerank candidate: {type(candidate).__name__}")


def _recency_value(item: MemoryItem) -> float:
    raw = item.updated_at or item.created_at
    if not raw:
        return 0.5
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age_days = max(
            0.0,
            (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
            / 86400.0,
        )
    except (TypeError, ValueError):
        return 0.5
    return math.exp(-age_days / 30.0)


class LocalReranker(Reranker):
    """Deterministic rule/keyword/vector-fusion reranker (no external calls)."""

    requested_backend = "local"
    effective_backend = "local"
    degraded = False
    degradation_reason: str | None = None

    def __init__(
        self,
        *,
        base_weight: float = 0.50,
        lexical_weight: float = 0.42,
        importance_weight: float = 0.05,
        recency_weight: float = 0.03,
    ) -> None:
        self.base_weight = base_weight
        self.lexical_weight = lexical_weight
        self.importance_weight = importance_weight
        self.recency_weight = recency_weight

    @staticmethod
    def _lexical_score(query: str, item: MemoryItem) -> float:
        query_text = (query or "").strip().lower()
        if not query_text:
            return 0.0
        query_tokens = set(tokenize(query_text))
        haystack = f"{item.title}\n{item.content}".lower()
        doc_tokens = set(tokenize(haystack))
        if not query_tokens or not doc_tokens:
            return 0.0
        overlap = query_tokens & doc_tokens
        if not overlap:
            return 0.0
        coverage = len(overlap) / len(query_tokens)
        jaccard = len(overlap) / len(query_tokens | doc_tokens)
        score = 0.7 * coverage + 0.3 * jaccard
        if len(query_text) >= 2 and query_text in haystack:
            score = max(score, 0.90)
        if item.title and query_text in item.title.lower():
            score = max(score, 0.95)
        if query_text == item.content.strip().lower():
            score = 1.0
        return _clamp(score)

    def rerank(
        self,
        query: str,
        candidates: Sequence[MemorySearchHit],
        top_k: int = 5,
    ) -> list[MemorySearchHit]:
        hits = [_coerce_hit(candidate) for candidate in (candidates or [])]
        scored: list[MemorySearchHit] = []
        for hit in hits:
            item = hit.memory
            base = _clamp(hit.score)
            lexical = self._lexical_score(query, item)
            combined = (
                self.base_weight * base
                + self.lexical_weight * lexical
                + self.importance_weight * _clamp(item.importance)
                + self.recency_weight * _recency_value(item)
            )
            combined = round(_clamp(combined), 6)
            scored.append(
                MemorySearchHit(
                    memory=item,
                    score=combined,
                    rerank_score=combined,
                    keyword_score=hit.keyword_score,
                    vector_score=hit.vector_score,
                )
            )
        scored.sort(
            key=lambda hit: (
                hit.score,
                hit.memory.importance,
                hit.memory.updated_at or "",
            ),
            reverse=True,
        )
        limit = max(1, int(top_k))
        return scored[:limit]


class ApiReranker(Reranker):
    """Lazy HTTP reranker placeholder; falls back to LocalReranker on failure."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        fallback: Reranker | None = None,
        client: Any | None = None,
        timeout_ms: int = 3000,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip() or None
        self.fallback = fallback or LocalReranker()
        self.client = client
        self.timeout_ms = max(100, int(timeout_ms or 3000))
        self.on_degrade = on_degrade
        self.requested_backend = "api"
        self.effective_backend = "api"
        self.degraded = False
        self.degradation_reason: str | None = None
        self._notified = False
        if client is None and not self.configured:
            self._mark_degraded("missing_credentials:reranker")

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key) or self.client is not None

    def _mark_degraded(self, reason: str) -> None:
        self.degraded = True
        self.effective_backend = "local"
        self.degradation_reason = reason[:200]
        if self.on_degrade is not None and not self._notified:
            self._notified = True
            try:
                self.on_degrade(self.degradation_reason)
            except Exception:
                pass

    def _url(self) -> str:
        if self.base_url:
            if "rerank" in self.base_url.rsplit("/", 1)[-1]:
                return self.base_url
            return self.base_url + "/rerank"
        return "http://reranker.local/rerank"

    def _post(self, payload: dict[str, Any]) -> Any:
        url = self._url()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        timeout = self.timeout_ms / 1000.0
        if self.client is not None:
            post = getattr(self.client, "post", None)
            if callable(post):
                return post(url, json=payload, headers=headers, timeout=timeout)
            request = getattr(self.client, "request", None)
            if callable(request):
                return request(
                    "POST", url, json=payload, headers=headers, timeout=timeout
                )
            raise TypeError("reranker_client_missing_post")
        import httpx  # lazy optional external call

        with httpx.Client(timeout=timeout) as http:
            return http.post(url, json=payload, headers=headers)

    def rerank(
        self,
        query: str,
        candidates: Sequence[MemorySearchHit],
        top_k: int = 5,
    ) -> list[MemorySearchHit]:
        hits = [_coerce_hit(candidate) for candidate in (candidates or [])]
        if not hits:
            return []
        if self.degraded or not self.configured:
            if not self.degraded:
                self._mark_degraded("missing_credentials:reranker")
            return list(self.fallback.rerank(query, hits, top_k))
        try:
            payload = {
                "query": query,
                "documents": [
                    hit.memory.content or hit.memory.title for hit in hits
                ],
                "top_k": max(1, int(top_k)),
            }
            response = self._post(payload)
            status_code = int(getattr(response, "status_code", 200) or 0)
            if status_code >= 400:
                raise RuntimeError(f"reranker_http_status:{status_code}")
            data = response.json() if hasattr(response, "json") else response
            if not isinstance(data, dict):
                raise TypeError("reranker_response_not_mapping")
            raw_results = data.get("results")
            if raw_results is None:
                raw_results = data.get("data")
            if not isinstance(raw_results, list) or not raw_results:
                raise ValueError("reranker_empty_result")
            reranked: list[MemorySearchHit] = []
            for position, entry in enumerate(raw_results):
                if not isinstance(entry, dict):
                    continue
                index = entry.get("index", position)
                try:
                    index_int = int(index)
                except (TypeError, ValueError):
                    continue
                if index_int < 0 or index_int >= len(hits):
                    continue
                raw_score = entry.get(
                    "relevance_score", entry.get("score", entry.get("rerank_score"))
                )
                try:
                    score = float(raw_score)
                except (TypeError, ValueError):
                    score = 0.0
                original = hits[index_int]
                reranked.append(
                    MemorySearchHit(
                        memory=original.memory,
                        score=score,
                        rerank_score=score,
                        keyword_score=original.keyword_score,
                        vector_score=original.vector_score,
                    )
                )
            if not reranked:
                raise ValueError("reranker_no_valid_results")
            reranked.sort(key=lambda hit: hit.score, reverse=True)
            return reranked[: max(1, int(top_k))]
        except Exception as exc:
            self._mark_degraded(safe_reason(exc, "reranker_unavailable"))
            return list(self.fallback.rerank(query, hits, top_k))


def build_reranker(
    settings: Settings, tracker: DegradationTracker | None = None
) -> Reranker:
    requested = (settings.reranker_backend or "mock").strip().casefold()
    requested = requested or "mock"
    if requested in {"mock", "local"}:
        adapter = LocalReranker()
        adapter.requested_backend = requested
        if tracker is not None:
            tracker.register(
                "reranker", requested=requested, effective="local"
            )
        return adapter
    if requested == "api":
        if not settings.reranker_base_url or not settings.reranker_api_key:
            adapter = LocalReranker()
            adapter.requested_backend = "api"
            adapter.degraded = True
            adapter.degradation_reason = "missing_credentials:reranker"
            if tracker is not None:
                tracker.register(
                    "reranker",
                    requested="api",
                    effective="local",
                    degraded=True,
                    reason=adapter.degradation_reason,
                )
            return adapter

        def _on_degrade(reason: str) -> None:
            if tracker is not None:
                tracker.degrade(
                    "reranker",
                    requested="api",
                    effective="local",
                    reason=reason,
                )

        adapter = ApiReranker(
            settings.reranker_base_url,
            settings.reranker_api_key,
            on_degrade=_on_degrade,
        )
        if tracker is not None:
            tracker.register(
                "reranker", requested="api", effective="api"
            )
        return adapter
    adapter = LocalReranker()
    adapter.requested_backend = requested
    adapter.degraded = True
    adapter.degradation_reason = f"unsupported_reranker_backend:{requested}"
    if tracker is not None:
        tracker.register(
            "reranker",
            requested=requested,
            effective="local",
            degraded=True,
            reason=adapter.degradation_reason,
        )
    return adapter


__all__ = ["ApiReranker", "LocalReranker", "build_reranker"]
