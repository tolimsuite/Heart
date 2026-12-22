from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.ids import iso_after, iso_now, new_id, sha256_text
from app.domain.models.memory import (
    ARTIFACT_MEMORY,
    KNOWLEDGE_MEMORY,
    MEMORY_TYPES,
    MULTIMODAL_MEMORY_TYPES,
    NEGATIVE_MEMORY,
    PROJECT_MEMORY,
    SESSION_MEMORY,
    USER_PROFILE,
    WORKING_MEMORY,
    MemoryItem,
    MemoryRef,
    MemorySearchHit,
)
from app.capabilities.memory.memory.decay import (
    DEFAULT_LOW_IMPORTANCE,
    run_memory_decay,
)
from app.capabilities.memory.memory.feedback import (
    FEEDBACK_EFFECTS,
    apply_feedback_effect,
    negative_feedback_active,
)
from app.capabilities.memory.memory.hybrid import (
    bm25_scores,
    fuse_hybrid_score,
    normalize_scores,
)
from app.domain.policies.clean import CleanResult, TextCleaner
from app.domain.policies.filter import ContentFilter, FilterResult
from app.domain.policies.quality import QualityScorer
from app.domain.policies.timeline import (
    CONFLICT_MEMORY_TYPES,
    apply_supersede,
    detect_temporal_conflicts,
    is_validity_expired,
    temporal_filters_ok,
)
from app.domain.policies.admission import (
    DECISION_ACCEPT,
    DECISION_QUARANTINE,
    DECISION_REJECT,
    INPUT_CHITCHAT,
    INPUT_EPHEMERAL,
    INPUT_INVALID,
    INPUT_SYSTEM,
    INPUT_TEST,
    AdmissionAssessment,
    AdmissionPolicy,
)
from app.domain.ports import (
    AuditPort,
    DatabasePort,
    MemoryBackend,
    MemoryStorePort,
    VectorStore,
)
from app.domain.text import extract_keywords
from app.capabilities.media.dedup.service import DedupDecision, Deduplicator


def _safe_json(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(value or "")
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError):
        return default


_TTL_DAYS: dict[str, int] = {
    WORKING_MEMORY: 1,
    SESSION_MEMORY: 7,
    USER_PROFILE: 365,
    PROJECT_MEMORY: 90,
    KNOWLEDGE_MEMORY: 180,
    ARTIFACT_MEMORY: 30,
    NEGATIVE_MEMORY: 30,
    "image_memory": 120,
    "audio_memory": 120,
    "video_memory": 120,
    "document_memory": 180,
    "entity_memory": 365,
    "relation_memory": 365,
}

_GREETING_RE = re.compile(
    r"^(?:你好|您好|嗨|哈喽|hello|hi|hey|早上好|中午好|下午好|晚上好|"
    r"晚安|谢谢|感谢|多谢|thanks|thank\s+you|ok|okay|好的|收到|在吗|辛苦了)"
    r"[\s!！。.,，~～呀啊哦呢吧]*$",
    re.IGNORECASE,
)

_NEGATIVE_RE = re.compile(
    r"不要|别用|别选|避免|不能|不可|禁止|错误|失败|踩坑|不推荐|不适用|"
    r"不喜欢|千万别|勿用"
)
_PROFILE_RE = re.compile(
    r"我喜欢|我偏好|我习惯|我的|我是|记住我|用户喜欢|用户偏好|用户习惯|"
    r"生日|常用|偏好"
)
_ARTIFACT_RE = re.compile(r"文件|图片|视频|音频|附件|素材|产物|截图|封面")
_KNOWLEDGE_RE = re.compile(
    r"原理|定义|概念|知识|结论|文档|资料|步骤|方法|最佳实践|是什么|如何|"
    r"教程|规范|说明"
)
_WORKING_RE = re.compile(r"当前|正在|临时|待办|下一步|本次任务|现在")
_SESSION_RE = re.compile(r"这次会话|本会话|本次会话|刚刚|上一轮|前面提到|对话中")

_FEEDBACK_DELTA = {
    "adopted": 0.08,
    "corrected": 0.02,
    "rejected": -0.15,
}
_CONFLICT_CONFIRM_CONFIDENCE = 0.65
_CONFLICT_REASON = "temporal_conflict"


class MemoryWriteEvaluation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    worthy: bool
    worth_remembering: bool | None = None
    memory_type: str
    scope: str = "project"
    importance: float = 0.5
    confidence: float = 0.5
    ttl_at: str | None = None
    source_type: str | None = None
    pollution_risk: float = 0.0
    decision: str = "reject"
    reason: str = ""
    suggested_title: str = ""
    safety_categories: list[str] = Field(default_factory=list)
    poison_risk: float = 0.0
    poison_reasons: list[str] = Field(default_factory=list)

    def model_post_init(self, __context: Any) -> None:
        if self.worth_remembering is None:
            self.worth_remembering = self.worthy
        if self.decision == "reject" and self.worthy:
            self.decision = "accept"


class MemoryWriteResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    written: bool
    memory: MemoryItem | None = None
    evaluation: MemoryWriteEvaluation
    filter: FilterResult | dict[str, Any] = Field(default_factory=dict)
    clean: CleanResult | dict[str, Any] = Field(default_factory=dict)
    quality_score: float = 0.0
    dedup: DedupDecision
    skipped_reason: str | None = None
    candidate: Any | None = None
    admission: Any | None = None
    timeline: dict[str, Any] | None = None
    conflict: dict[str, Any] | None = None


def _clamp(value: float, lower: float = 0.0, upper: float = 1.0) -> float:
    return max(lower, min(upper, value))


def _policy_probability(config: dict[str, Any], key: str, default: float) -> float:
    try:
        value = float(config.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if 0.0 <= value <= 1.0 else default


def _is_expired(ttl_at: str | None) -> bool:
    if not ttl_at:
        return False
    try:
        parsed = datetime.fromisoformat(ttl_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed <= datetime.now(timezone.utc)
    except ValueError:
        return False


def _unique_decision(reason: str = "skipped") -> DedupDecision:
    return DedupDecision(
        decision="unique",
        level="text",
        similarity=0.0,
        reasons=[reason],
    )


class MemoryService:
    """High-level memory lifecycle service used by the orchestrator."""

    def __init__(
        self,
        db: DatabasePort,
        store: MemoryStorePort,
        vector_store: VectorStore,
        deduplicator: Deduplicator,
        audit: AuditPort | None = None,
        backend: MemoryBackend | None = None,
        cache: Any | None = None,
        safety: Any | None = None,
        metrics: Any | None = None,
        timeline: Any | None = None,
        reranker: Any | None = None,
        hybrid_recall_enabled: bool = True,
        decay_enabled: bool = False,
        decay_ttl_days: int = 90,
        poison_guard: Any | None = None,
        multimodal_enabled: bool = False,
        policy_engine: Any | None = None,
    ) -> None:
        self.db = db
        self.store = store
        self.vector_store = vector_store
        self.deduplicator = deduplicator
        self.audit = audit
        self.backend = backend
        self.cache = cache
        self.safety = safety
        self.metrics_registry = metrics
        self.timeline = timeline
        self.reranker = reranker
        self.hybrid_recall_enabled = bool(hybrid_recall_enabled)
        self.decay_enabled = bool(decay_enabled)
        self.decay_ttl_days = max(1, int(decay_ttl_days or 90))
        self.filter = ContentFilter()
        self.cleaner = TextCleaner()
        self.quality = QualityScorer()
        self.admission_policy = AdmissionPolicy()
        self.policy_engine = policy_engine
        self.poison_guard = poison_guard
        self.multimodal_enabled = bool(multimodal_enabled)
        self.allowed_memory_types: tuple[str, ...] = (
            tuple(MEMORY_TYPES) + tuple(MULTIMODAL_MEMORY_TYPES)
            if self.multimodal_enabled
            else tuple(MEMORY_TYPES)
        )

    def _memory_policy(self, tenant_id: Any) -> dict[str, Any]:
        engine = getattr(self, "policy_engine", None)
        if engine is None:
            return {}
        try:
            return engine.get_effective_config("memory", tenant_id) or {}
        except Exception:
            return {}

    # ------------------------------------------------------------------
    # Audit helper
    # ------------------------------------------------------------------
    def _audit(
        self,
        action: str,
        *,
        tenant_id: str,
        user_id: str,
        resource_type: str | None = None,
        resource_id: str | None = None,
        status: str = "ok",
        detail: dict[str, Any] | None = None,
    ) -> None:
        if self.audit is None:
            return
        trace_id = "memory-service"
        if detail and detail.get("trace_id"):
            trace_id = str(detail["trace_id"])
        self.audit.log(
            action,
            tenant_id=tenant_id,
            user_id=user_id,
            trace_id=trace_id,
            resource_type=resource_type,
            resource_id=resource_id,
            status=status,
            detail=detail or {},
        )

    # ------------------------------------------------------------------
    # Recall / injection
    # ------------------------------------------------------------------
    def _memory_lineage(self, tenant_id: str, memory_id: str) -> list[dict[str, Any]]:
        lineage = self.store.list_lineage(tenant_id, "memory", memory_id)
        alternate = self.store.list_lineage(tenant_id, "memory_item", memory_id)
        if alternate:
            seen = {entry.get("id") for entry in lineage}
            lineage.extend(entry for entry in alternate if entry.get("id") not in seen)
        return lineage

    def _touch_access(self, item: MemoryItem) -> None:
        touch = getattr(self.store, "touch_access", None)
        if callable(touch):
            touch(item.id)
        else:
            self.store.update(
                item.id,
                access_count=item.access_count + 1,
                last_accessed_at=iso_now(),
            )

    def _recall_cache_key(
        self,
        *,
        query_text: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None,
        canvas_id: str | None,
        scope: str | None,
        type_filter: set[str] | None,
        top_k: int,
    ) -> str | None:
        if self.cache is None:
            return None
        is_working = bool(
            (type_filter or set()) & {WORKING_MEMORY, SESSION_MEMORY}
        ) or (scope or "").casefold() in {"session", "canvas"}
        if not is_working:
            return None
        version = self.cache.get(
            f"memory:recall:version:{tenant_id}:{user_id}"
        ) or "0"
        return (
            "memory:recall:"
            f"{tenant_id}:{user_id}:{project_id or '-'}:{canvas_id or '-'}:"
            f"{scope or '-'}:{','.join(sorted(type_filter or []))}:{top_k}:"
            f"{version}:{sha256_text(query_text)[:16]}"
        )

    def _bump_recall_version(self, tenant_id: str, user_id: str) -> None:
        if self.cache is None:
            return
        try:
            self.cache.incr(
                f"memory:recall:version:{tenant_id}:{user_id}",
                ttl_seconds=86_400,
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # V3 timeline / reranker diagnostics and hybrid recall
    # ------------------------------------------------------------------
    def _timeline_status(self) -> dict[str, Any]:
        timeline = self.timeline
        if timeline is None:
            return {
                "requested_backend": "local",
                "backend": "local",
                "effective_backend": "local",
                "degraded": False,
                "degradation_reason": None,
            }
        effective = getattr(timeline, "effective_backend", "local")
        return {
            "requested_backend": getattr(timeline, "requested_backend", "local"),
            "backend": effective,
            "effective_backend": effective,
            "degraded": bool(getattr(timeline, "degraded", False)),
            "degradation_reason": getattr(timeline, "degradation_reason", None),
        }

    def _reranker_status(self) -> dict[str, Any]:
        reranker = self.reranker
        if reranker is None:
            return {
                "requested_backend": "none",
                "backend": "none",
                "effective_backend": "none",
                "degraded": False,
                "degradation_reason": None,
            }
        effective = getattr(reranker, "effective_backend", "local")
        return {
            "requested_backend": getattr(reranker, "requested_backend", "local"),
            "backend": effective,
            "effective_backend": effective,
            "degraded": bool(getattr(reranker, "degraded", False)),
            "degradation_reason": getattr(reranker, "degradation_reason", None),
        }

    def _memory_ref(
        self,
        item: MemoryItem,
        score: float,
        *,
        rerank_score: float | None = None,
        recall_score: float | None = None,
        keyword_score: float | None = None,
        vector_score: float | None = None,
    ) -> MemoryRef:
        timeline_info = self._timeline_status()
        timeline_state = {
            "valid_time": item.valid_time,
            "transaction_time": item.transaction_time,
            "superseded_by": item.superseded_by,
            "status": item.status,
            "backend": timeline_info.get("backend", "local"),
            "degraded": bool(timeline_info.get("degraded")),
            "degradation_reason": timeline_info.get("degradation_reason"),
        }
        return MemoryRef(
            memory_id=item.id,
            memory_type=item.memory_type,
            content=item.content,
            score=round(float(score), 6),
            importance=item.importance,
            project_id=item.project_id,
            canvas_id=item.canvas_id,
            title=item.title,
            lineage=self._memory_lineage(item.tenant_id, item.id),
            rerank_score=(
                round(float(rerank_score), 6)
                if rerank_score is not None
                else None
            ),
            recall_score=(
                round(float(recall_score), 6)
                if recall_score is not None
                else None
            ),
            keyword_score=(
                round(float(keyword_score), 6)
                if keyword_score is not None
                else None
            ),
            vector_score=(
                round(float(vector_score), 6)
                if vector_score is not None
                else None
            ),
            status=item.status,
            valid_time=item.valid_time,
            transaction_time=item.transaction_time,
            superseded_by=item.superseded_by,
            timeline=timeline_state,
            metadata=dict(item.metadata),
        )

    def _recall_hybrid(
        self,
        *,
        query_text: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None,
        canvas_id: str | None,
        scope: str | None,
        memory_types: Sequence[str] | str | None,
        type_filter: set[str] | None,
        scope_filter: set[str] | None,
        top_k: int,
        valid_time: Any = None,
        transaction_time: Any = None,
        time_range: Any = None,
        include_history: bool = False,
    ) -> list[MemoryRef]:
        if self.decay_enabled:
            try:
                self.apply_decay(tenant_id=tenant_id)
            except Exception:
                pass
        has_temporal_filter = any(
            value is not None
            for value in (valid_time, transaction_time, time_range)
        ) or include_history
        cache_key = None
        if not has_temporal_filter:
            cache_key = self._recall_cache_key(
                query_text=query_text,
                tenant_id=tenant_id,
                user_id=user_id,
                project_id=project_id,
                canvas_id=canvas_id,
                scope=scope,
                type_filter=type_filter,
                top_k=max(1, int(top_k)),
            )
        if cache_key:
            try:
                cached = self.cache.get_json(cache_key) if self.cache else None
            except Exception:
                cached = None
            if isinstance(cached, list):
                try:
                    return [
                        MemoryRef.model_validate(item) for item in cached
                    ][: max(1, int(top_k))]
                except Exception:
                    pass

        def scope_ok(item: MemoryItem) -> bool:
            if type_filter is not None and item.memory_type not in type_filter:
                return False
            if scope_filter is not None and item.scope not in scope_filter:
                return False
            if project_id is not None and item.project_id not in (None, project_id):
                return False
            if canvas_id is not None and item.canvas_id not in (None, canvas_id):
                return False
            return True

        def visible(item: MemoryItem) -> bool:
            if not include_history:
                if item.status != "active":
                    return False
                if item.superseded_by:
                    return False
                if _is_expired(item.ttl_at):
                    return False
                if is_validity_expired(item):
                    return False
                if negative_feedback_active(item):
                    return False
            elif item.status == "forgotten":
                return False
            if not temporal_filters_ok(
                item,
                valid_time=valid_time,
                transaction_time=transaction_time,
                time_range=time_range,
            ):
                return False
            return scope_ok(item)

        items: dict[str, MemoryItem] = {}
        keyword_scores: dict[str, float] = {}
        vector_scores: dict[str, float] = {}

        if include_history:
            try:
                raw_items = self.store.list_candidates(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    memory_types=memory_types,
                    status=None,
                    limit=max(200, min(2000, int(top_k) * 40)),
                )
            except Exception:
                raw_items = []
            for item in raw_items:
                items[item.id] = item

        try:
            keyword_hits = self.store.search_keyword(
                query_text,
                tenant_id=tenant_id,
                user_id=user_id,
                memory_types=memory_types,
                limit=max(50, int(top_k) * 10),
            )
        except Exception:
            keyword_hits = []
        for item, score in keyword_hits:
            if item is None:
                continue
            if item.id not in items:
                items[item.id] = item
            keyword_scores[item.id] = max(
                keyword_scores.get(item.id, 0.0), float(score or 0.0)
            )

        try:
            vector_hits = self.vector_store.search(
                query_text,
                top_k=max(30, int(top_k) * 10),
                filters={"tenant_id": tenant_id, "user_id": user_id},
            )
        except Exception:
            vector_hits = []
        for hit in vector_hits:
            item = items.get(hit.item_id)
            if item is None:
                try:
                    item = self.store.get(hit.item_id)
                except Exception:
                    item = None
            if item is None:
                continue
            if item.tenant_id != tenant_id or item.user_id != user_id:
                continue
            items[item.id] = item
            vector_scores[item.id] = max(
                vector_scores.get(item.id, 0.0), _clamp(float(hit.score))
            )

        if items:
            ordered_items = list(items.values())
            documents = [
                f"{item.title}\n{item.content}" for item in ordered_items
            ]
            raw_bm25 = bm25_scores(query_text, documents)
            bm25_norm = normalize_scores(
                {
                    item.id: raw_bm25[index]
                    for index, item in enumerate(ordered_items)
                }
            )
            for item_id, bm25_value in bm25_norm.items():
                if bm25_value <= 0:
                    continue
                legacy = keyword_scores.get(item_id, 0.0)
                keyword_scores[item_id] = (
                    0.6 * legacy + 0.4 * bm25_value
                    if legacy > 0
                    else bm25_value
                )

        scored: list[MemorySearchHit] = []
        for item in items.values():
            if not visible(item):
                continue
            keyword_score = keyword_scores.get(item.id, 0.0)
            vector_score = vector_scores.get(item.id, 0.0)
            if keyword_score <= 0 and vector_score <= 0:
                continue
            fused = fuse_hybrid_score(
                keyword_score, vector_score, item.importance
            )
            if fused <= 0:
                continue
            scored.append(
                MemorySearchHit(
                    memory=item,
                    score=fused,
                    keyword_score=round(keyword_score, 6),
                    vector_score=round(vector_score, 6),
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
        recall_scores = {hit.memory.id: hit.score for hit in scored}

        reranked = False
        if self.reranker is not None and scored:
            try:
                reranked_hits = self.reranker.rerank(
                    query_text, scored, max(1, int(top_k))
                )
                if reranked_hits:
                    scored = list(reranked_hits)
                    reranked = True
            except Exception:
                reranked = False

        selected = scored[: max(1, int(top_k))]
        refs: list[MemoryRef] = []
        for hit in selected:
            item = hit.memory
            rerank_score = getattr(hit, "rerank_score", None)
            if reranked and rerank_score is None:
                rerank_score = hit.score
            refs.append(
                self._memory_ref(
                    item,
                    hit.score,
                    rerank_score=rerank_score if reranked else None,
                    recall_score=recall_scores.get(item.id),
                    keyword_score=keyword_scores.get(item.id),
                    vector_score=vector_scores.get(item.id),
                )
            )
            self._touch_access(item)

        reranker_info = self._reranker_status()
        timeline_info = self._timeline_status()
        self._audit(
            "memory.recall",
            tenant_id=tenant_id,
            user_id=user_id,
            resource_type="memory",
            status="ok",
            detail={
                "query": query_text[:200],
                "returned": len(refs),
                "hybrid": True,
                "reranked": bool(reranked),
                "reranker": reranker_info.get("backend"),
                "degraded": bool(
                    reranker_info.get("degraded")
                    or timeline_info.get("degraded")
                ),
            },
        )
        if cache_key and self.cache is not None:
            try:
                self.cache.set_json(
                    cache_key,
                    [ref.model_dump() for ref in refs],
                    ttl_seconds=15,
                )
            except Exception:
                pass
        return refs

    def recall(
        self,
        query: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        scope: str | None = None,
        memory_types: Sequence[str] | str | None = None,
        top_k: int = 5,
        valid_time: Any | None = None,
        transaction_time: Any | None = None,
        time_range: Any | None = None,
        include_history: bool = False,
    ) -> list[MemoryRef]:
        query_text = (query or "").strip()
        if not query_text or top_k <= 0:
            return []

        if isinstance(memory_types, str):
            type_filter = {memory_types}
        elif memory_types is None:
            type_filter = None
        else:
            type_filter = set(memory_types) or None
        scope_filter = {scope} if isinstance(scope, str) and scope.strip() else None

        if self.hybrid_recall_enabled:
            return self._recall_hybrid(
                query_text=query_text,
                tenant_id=tenant_id,
                user_id=user_id,
                project_id=project_id,
                canvas_id=canvas_id,
                scope=scope,
                memory_types=memory_types,
                type_filter=type_filter,
                scope_filter=scope_filter,
                top_k=top_k,
                valid_time=valid_time,
                transaction_time=transaction_time,
                time_range=time_range,
                include_history=include_history,
            )

        def scope_ok(item: MemoryItem) -> bool:
            if type_filter is not None and item.memory_type not in type_filter:
                return False
            if scope_filter is not None and item.scope not in scope_filter:
                return False
            if project_id is not None and item.project_id not in (None, project_id):
                return False
            if canvas_id is not None and item.canvas_id not in (None, canvas_id):
                return False
            return True

        # Mem0-shaped backend path. LocalMemoryBackend is the V1 fallback.
        if self.backend is not None:
            cache_key = self._recall_cache_key(
                query_text=query_text,
                tenant_id=tenant_id,
                user_id=user_id,
                project_id=project_id,
                canvas_id=canvas_id,
                scope=scope,
                type_filter=type_filter,
                top_k=max(1, int(top_k)),
            )
            if cache_key:
                try:
                    cached = self.cache.get_json(cache_key) if self.cache else None
                except Exception:
                    cached = None
                if isinstance(cached, list):
                    try:
                        return [
                            MemoryRef.model_validate(item) for item in cached
                        ][: max(1, int(top_k))]
                    except Exception:
                        pass
            filters: dict[str, Any] = {
                "tenant_id": tenant_id,
                "user_id": user_id,
            }
            if project_id is not None:
                filters["project_id"] = project_id
            if canvas_id is not None:
                filters["canvas_id"] = canvas_id
            if scope_filter:
                filters["scope"] = next(iter(scope_filter))
            if type_filter:
                filters["memory_types"] = sorted(type_filter)
            hits = self.backend.search(query_text, filters, top_k=max(1, int(top_k)))
            refs: list[MemoryRef] = []
            for hit in hits:
                item = hit.memory
                if item.status != "active" or _is_expired(item.ttl_at):
                    continue
                if not scope_ok(item):
                    continue
                refs.append(
                    MemoryRef(
                        memory_id=item.id,
                        memory_type=item.memory_type,
                        content=item.content,
                        score=hit.score,
                        importance=item.importance,
                        project_id=item.project_id,
                        canvas_id=item.canvas_id,
                        title=item.title,
                        lineage=self._memory_lineage(tenant_id, item.id),
                        metadata=dict(item.metadata),
                    )
                )
                self._touch_access(item)
            self._audit(
                "memory.recall",
                tenant_id=tenant_id,
                user_id=user_id,
                resource_type="memory",
                status="ok",
                detail={"query": query_text[:200], "returned": len(refs)},
            )
            if cache_key and self.cache is not None:
                try:
                    self.cache.set_json(
                        cache_key,
                        [ref.model_dump() for ref in refs],
                        ttl_seconds=15,
                    )
                except Exception:
                    pass
            return refs[: max(1, int(top_k))]

        keyword_scores: dict[str, float] = {}
        vector_scores: dict[str, float] = {}
        items: dict[str, MemoryItem] = {}

        keyword_hits = self.store.search_keyword(
            query_text,
            tenant_id=tenant_id,
            user_id=user_id,
            memory_types=memory_types,
            limit=max(50, top_k * 10),
        )
        for item, score in keyword_hits:
            items[item.id] = item
            keyword_scores[item.id] = max(keyword_scores.get(item.id, 0.0), score)

        try:
            vector_hits = self.vector_store.search(
                query_text,
                top_k=max(30, top_k * 10),
                filters={"tenant_id": tenant_id, "user_id": user_id},
            )
        except Exception:
            vector_hits = []

        for hit in vector_hits:
            item = items.get(hit.item_id) or self.store.get(hit.item_id)
            if item is None:
                continue
            if item.tenant_id != tenant_id or item.user_id != user_id:
                continue
            items[item.id] = item
            vector_scores[item.id] = max(
                vector_scores.get(item.id, 0.0),
                _clamp(float(hit.score)),
            )

        ranked: list[tuple[MemoryItem, float]] = []
        for item_id, item in items.items():
            if item.status != "active":
                continue
            if _is_expired(item.ttl_at):
                continue
            if not scope_ok(item):
                continue
            keyword_score = keyword_scores.get(item_id, 0.0)
            vector_score = vector_scores.get(item_id, 0.0)
            if keyword_score <= 0 and vector_score <= 0:
                continue
            if keyword_score > 0 and vector_score > 0:
                fused = (
                    0.45 * keyword_score
                    + 0.55 * vector_score
                    + 0.05 * min(keyword_score, vector_score)
                )
            elif keyword_score > 0:
                fused = keyword_score
            else:
                fused = vector_score
            fused = _clamp(fused + 0.02 * item.importance)
            if fused <= 0:
                continue
            ranked.append((item, round(fused, 4)))

        ranked.sort(key=lambda pair: (pair[1], pair[0].importance, pair[0].updated_at), reverse=True)
        selected = ranked[: max(1, int(top_k))]

        refs: list[MemoryRef] = []
        for item, score in selected:
            lineage = self._memory_lineage(tenant_id, item.id)
            refs.append(
                MemoryRef(
                    memory_id=item.id,
                    memory_type=item.memory_type,
                    content=item.content,
                    score=score,
                    importance=item.importance,
                    project_id=item.project_id,
                    canvas_id=item.canvas_id,
                    title=item.title,
                    lineage=lineage,
                    metadata=dict(item.metadata),
                )
            )
            self._touch_access(item)

        self._audit(
            "memory.recall",
            tenant_id=tenant_id,
            user_id=user_id,
            resource_type="memory",
            status="ok",
            detail={"query": query_text[:200], "returned": len(refs)},
        )
        return refs

    def inject(self, memory_refs: list[MemoryRef], prompt_schema: Any) -> Any:
        references = [
            {
                "type": "memory",
                "memory_id": ref.memory_id,
                "memory_type": ref.memory_type,
                "summary": (ref.content or ref.title)[:300],
            }
            for ref in memory_refs
        ]
        memory_ids = [ref.memory_id for ref in memory_refs]

        if isinstance(prompt_schema, BaseModel):
            data = prompt_schema.model_dump(mode="python")
            merged_references = list(data.get("references") or [])
            merged_references.extend(references)
            data["references"] = merged_references
            data["memory_refs"] = memory_ids
            try:
                return type(prompt_schema).model_validate(data)
            except Exception:
                try:
                    dict_data = dict(data)
                    dict_data["memory_refs"] = [
                        {"memory_id": memory_id} for memory_id in memory_ids
                    ]
                    return type(prompt_schema).model_validate(dict_data)
                except Exception:
                    copied = prompt_schema.model_copy(deep=True)
                    return copied.model_copy(
                        update={
                            "references": merged_references,
                            "memory_refs": memory_ids,
                        }
                    )

        if isinstance(prompt_schema, dict):
            data = copy.deepcopy(prompt_schema)
            merged_references = list(data.get("references") or [])
            merged_references.extend(references)
            data["references"] = merged_references
            data["memory_refs"] = memory_ids
            return data

        raise TypeError("prompt_schema must be a Pydantic model or a dict")

    # ------------------------------------------------------------------
    # Write evaluation
    # ------------------------------------------------------------------
    def _infer_memory_type(self, content: str, context: dict[str, Any]) -> str:
        hinted = context.get("memory_type")
        if hinted in self.allowed_memory_types:
            return str(hinted)

        text = content or ""
        if _NEGATIVE_RE.search(text):
            return NEGATIVE_MEMORY
        if _PROFILE_RE.search(text):
            return USER_PROFILE
        if any(
            context.get(key)
            for key in ("artifact_id", "file_sha256", "artifact_type", "image_id", "video_id")
        ) or _ARTIFACT_RE.search(text):
            return ARTIFACT_MEMORY
        if context.get("task_type") == "working" or context.get("mode") == "working":
            return WORKING_MEMORY
        if context.get("session_id") or context.get("conversation_id") or _SESSION_RE.search(text):
            return SESSION_MEMORY
        if context.get("task_type") == "session":
            return SESSION_MEMORY
        if _WORKING_RE.search(text):
            return WORKING_MEMORY
        if _KNOWLEDGE_RE.search(text):
            return KNOWLEDGE_MEMORY
        return PROJECT_MEMORY

    @staticmethod
    def _suggested_title(content: str) -> str:
        first = re.split(r"[\n。！？!?；;]", content.strip(), maxsplit=1)[0].strip()
        first = re.sub(r"\s+", " ", first)
        if len(first) > 40:
            first = first[:40].rstrip("，,、:： ") + "…"
        return first or "记忆片段"

    def write_evaluate(
        self,
        content: str,
        context: dict[str, Any] | None = None,
    ) -> MemoryWriteEvaluation:
        context_data = dict(context or {})
        policy_config = self._memory_policy(context_data.get("tenant_id"))
        text = (content or "").strip()
        hinted = context_data.get("memory_type")
        memory_type = hinted if hinted in self.allowed_memory_types else PROJECT_MEMORY
        source_type = context_data.get("source_type")
        classification = self.admission_policy.classifier.classify(
            text, source_type=source_type, metadata=context_data
        )
        suggested_title = self._suggested_title(text) if text else ""

        quality_score = self.quality.score(text, context_data)
        try:
            quality_hint = context_data.get("quality_score")
            if quality_hint is not None:
                quality_score = _clamp(float(quality_hint))
        except (TypeError, ValueError):
            pass
        quality_decision = context_data.get("quality_decision")
        confidence_raw = context_data.get("confidence", quality_score)
        try:
            confidence = _clamp(float(confidence_raw))
        except (TypeError, ValueError):
            confidence = 0.5

        safety_categories: list[str] = []
        if self.safety is not None and text:
            try:
                safety_result = self.safety.check(text, stage="input")
            except Exception:
                safety_result = None
            if safety_result is not None:
                safety_categories = list(safety_result.categories)
                if self.metrics_registry is not None:
                    try:
                        self.metrics_registry.record_safety(
                            blocked=safety_result.blocked,
                            categories=safety_result.categories,
                        )
                        if safety_result.pii_types:
                            self.metrics_registry.record_pii(safety_result.pii_types)
                    except Exception:
                        pass
                if safety_result.blocked:
                    return MemoryWriteEvaluation(
                        worthy=False,
                        worth_remembering=False,
                        memory_type=memory_type,
                        scope="session",
                        importance=0.0,
                        confidence=confidence,
                        ttl_at=None,
                        source_type=source_type,
                        pollution_risk=1.0,
                        decision=DECISION_REJECT,
                        reason="safety_blocked:"
                        + ",".join(safety_result.categories or ["policy"]),
                        suggested_title=suggested_title,
                        safety_categories=safety_categories,
                    )

        if not text:
            return MemoryWriteEvaluation(
                worthy=False,
                worth_remembering=False,
                memory_type=memory_type,
                importance=0.0,
                confidence=0.0,
                ttl_at=None,
                source_type=source_type,
                pollution_risk=1.0,
                decision=DECISION_REJECT,
                reason="empty_content",
                suggested_title="",
            )

        poison_result = None
        if self.poison_guard is not None:
            try:
                poison_result = self.poison_guard.evaluate(text, context_data)
            except Exception:
                poison_result = None
        if poison_result and poison_result.get("triggered"):
            reasons = list(poison_result.get("poison_reasons") or [])
            poison_risk = float(poison_result.get("poison_risk") or 0.0)
            return MemoryWriteEvaluation(
                worthy=True,
                worth_remembering=True,
                memory_type=memory_type,
                scope="project",
                importance=0.5,
                confidence=min(confidence, 0.4),
                ttl_at=iso_after(30 * 86400),
                source_type=source_type,
                pollution_risk=max(poison_risk, 0.9),
                decision=DECISION_QUARANTINE,
                reason="memory_poison:" + ",".join(reasons),
                suggested_title=suggested_title,
                safety_categories=safety_categories,
                poison_risk=poison_risk,
                poison_reasons=reasons,
            )

        memory_type = self._infer_memory_type(text, context_data)
        if classification.input_class == INPUT_EPHEMERAL:
            memory_type = SESSION_MEMORY
        ttl_map = policy_config.get("ttl_days") if isinstance(policy_config.get("ttl_days"), dict) else {}
        try:
            ttl_days = max(1, int(ttl_map.get(memory_type, _TTL_DAYS.get(memory_type, 90))))
        except (TypeError, ValueError):
            ttl_days = _TTL_DAYS.get(memory_type, 90)
        ttl_at = context_data.get("ttl_at") or iso_after(ttl_days * 86400)

        if classification.input_class in {
            INPUT_CHITCHAT,
            INPUT_TEST,
            INPUT_INVALID,
            INPUT_SYSTEM,
        }:
            return MemoryWriteEvaluation(
                worthy=False,
                worth_remembering=False,
                memory_type=memory_type,
                scope="session",
                importance=0.0,
                confidence=confidence,
                ttl_at=None,
                source_type=source_type,
                pollution_risk=1.0
                if classification.input_class == INPUT_SYSTEM
                else 0.85,
                decision=DECISION_REJECT,
                reason=classification.reason,
                suggested_title=suggested_title,
            )

        if len(text) < 4:
            return MemoryWriteEvaluation(
                worthy=False,
                worth_remembering=False,
                memory_type=memory_type,
                scope="session",
                importance=0.0,
                confidence=confidence,
                ttl_at=None,
                source_type=source_type,
                pollution_risk=0.8,
                decision=DECISION_REJECT,
                reason="too_short",
                suggested_title=suggested_title,
            )
        if quality_score < 0.18:
            return MemoryWriteEvaluation(
                worthy=False,
                worth_remembering=False,
                memory_type=memory_type,
                scope="project",
                importance=0.0,
                confidence=confidence,
                ttl_at=None,
                source_type=source_type,
                pollution_risk=0.6,
                decision=DECISION_REJECT,
                reason=f"low_quality:{quality_score:.4f}",
                suggested_title=suggested_title,
            )

        importance_base = {
            WORKING_MEMORY: 0.35,
            SESSION_MEMORY: 0.42,
            USER_PROFILE: 0.68,
            PROJECT_MEMORY: 0.60,
            KNOWLEDGE_MEMORY: 0.62,
            ARTIFACT_MEMORY: 0.52,
            NEGATIVE_MEMORY: 0.72,
        }.get(memory_type, 0.5)
        importance = _clamp(
            importance_base
            + min(0.12, len(text) / 1000.0 * 0.12)
            + (quality_score - 0.5) * 0.10
        )
        assessment = self.admission_policy.assess(
            text,
            source_type=source_type,
            metadata={**context_data, "quality_score": quality_score},
            quality_score=quality_score,
            quality_decision=quality_decision,
            memory_type_hint=memory_type,
            confidence_quarantine_threshold=_policy_probability(
                policy_config, "confidence_quarantine_threshold", 0.55
            ),
            pollution_quarantine_threshold=_policy_probability(
                policy_config, "pollution_quarantine_threshold", 0.65
            ),
        )
        if assessment.ttl_seconds is not None:
            ttl_at = iso_after(assessment.ttl_seconds)
        return MemoryWriteEvaluation(
            worthy=assessment.worth_remembering,
            worth_remembering=assessment.worth_remembering,
            memory_type=assessment.memory_type or memory_type,
            scope=assessment.scope,
            importance=round(importance, 4),
            confidence=assessment.confidence,
            ttl_at=ttl_at,
            source_type=assessment.source_type or source_type,
            pollution_risk=assessment.pollution_risk,
            decision=assessment.decision,
            reason=assessment.reason,
            suggested_title=suggested_title,
            safety_categories=safety_categories,
            poison_risk=float((poison_result or {}).get("poison_risk") or 0.0),
            poison_reasons=list((poison_result or {}).get("poison_reasons") or []),
        )

    # ------------------------------------------------------------------
    # Write pipeline
    # ------------------------------------------------------------------
    def _skipped_result(
        self,
        evaluation: MemoryWriteEvaluation,
        filter_result: FilterResult,
        clean_result: CleanResult,
        reason: str,
        quality_score: float = 0.0,
    ) -> MemoryWriteResult:
        return MemoryWriteResult(
            written=False,
            memory=None,
            evaluation=evaluation,
            filter=filter_result,
            clean=clean_result,
            quality_score=quality_score,
            dedup=_unique_decision("skipped"),
            skipped_reason=reason,
            candidate=None,
            admission=evaluation,
        )

    def _record_write_event(
        self,
        *,
        tenant_id: str,
        user_id: str,
        task_id: str | None,
        batch_id: str | None,
        memory_id: str | None,
        candidate_id: str | None,
        decision: str,
        reason: str | None,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO memory_write_event
              (id, tenant_id, user_id, task_id, batch_id, memory_id,
               candidate_id, decision, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                new_id("mevent"),
                tenant_id,
                user_id,
                task_id,
                batch_id,
                memory_id,
                candidate_id,
                decision,
                reason,
            ),
        )

    def _create_candidate(
        self,
        *,
        tenant_id: str,
        user_id: str,
        project_id: str | None,
        canvas_id: str | None,
        memory_type: str | None,
        scope: str,
        title: str,
        content: str,
        importance: float,
        confidence: float,
        pollution_risk: float,
        ttl_at: str | None,
        source_type: str | None,
        source_id: str | None,
        batch_id: str | None,
        decision: str,
        reason: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        candidate_id = new_id("cand")
        now = iso_now()
        self.db.execute(
            """
            INSERT INTO memory_candidate
              (id, tenant_id, user_id, project_id, canvas_id, memory_type,
               scope, title, content, content_hash, keywords_json, importance,
               confidence, pollution_risk, ttl_at, source_type, source_id,
               batch_id, decision, status, reason, metadata_json, created_at,
               updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
            """,
            (
                candidate_id,
                tenant_id,
                user_id,
                project_id,
                canvas_id,
                memory_type,
                scope,
                title,
                content,
                sha256_text(content),
                json.dumps(extract_keywords(content), ensure_ascii=False),
                importance,
                confidence,
                pollution_risk,
                ttl_at,
                source_type,
                source_id,
                batch_id,
                decision,
                reason,
                json.dumps(metadata, ensure_ascii=False, default=str),
                now,
                now,
            ),
        )
        return {
            "id": candidate_id,
            "status": "pending",
            "decision": decision,
            "memory_type": memory_type,
            "scope": scope,
            "content": content,
            "confidence": confidence,
            "pollution_risk": pollution_risk,
            "ttl_at": ttl_at,
            "source_type": source_type,
            "source_id": source_id,
            "batch_id": batch_id,
            "reason": reason,
            "created_at": now,
        }

    @staticmethod
    def _explicit_supersede_ids(metadata: dict[str, Any]) -> list[str]:
        raw = (
            metadata.get("supersedes")
            or metadata.get("supersede")
            or metadata.get("supersede_ids")
        )
        if isinstance(raw, str):
            value = raw.strip()
            return [value] if value else []
        if isinstance(raw, (list, tuple, set)):
            return [
                str(item).strip()
                for item in raw
                if isinstance(item, str) and item.strip()
            ]
        return []

    def _find_temporal_conflicts(
        self,
        *,
        content: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None,
        canvas_id: str | None,
        memory_type: str,
        allow_general: bool = True,
    ) -> list[tuple[MemoryItem, float, str]]:
        if memory_type not in CONFLICT_MEMORY_TYPES:
            return []
        try:
            candidates = self.store.list_candidates(
                tenant_id=tenant_id,
                user_id=user_id,
                memory_types=[memory_type],
                status="active",
                limit=500,
            )
        except Exception:
            return []
        filtered: list[MemoryItem] = []
        for item in candidates:
            if item.status != "active" or item.superseded_by:
                continue
            if _is_expired(item.ttl_at) or is_validity_expired(item):
                continue
            if negative_feedback_active(item):
                continue
            if memory_type != USER_PROFILE:
                if (item.project_id or None) != (project_id or None):
                    continue
                if (item.canvas_id or None) != (canvas_id or None):
                    continue
            filtered.append(item)
        return detect_temporal_conflicts(
            content, memory_type, filtered, allow_general=allow_general
        )

    def write(self, *args: Any, **kwargs: Any) -> MemoryWriteResult:
        transaction = getattr(self.db, "transaction", None)
        if callable(transaction) and not getattr(self, "_in_write_transaction", False):
            self._in_write_transaction = True
            try:
                with transaction():
                    return self._write(*args, **kwargs)
            finally:
                self._in_write_transaction = False
        return self._write(*args, **kwargs)

    def _write(
        self,
        content: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_type: str | None = None,
        scope: str = "project",
        metadata: dict[str, Any] | None = None,
        source_type: str | None = None,
        source_id: str | None = None,
        file_sha256: str | None = None,
        title: str | None = None,
        quality_score: float | None = None,
        importance: float | None = None,
        keywords: list[str] | None = None,
        task_id: str | None = None,
        batch_id: str | None = None,
    ) -> MemoryWriteResult:
        metadata_dict = dict(metadata or {})
        if (
            metadata_dict.get("valid_until") is None
            and metadata_dict.get("valid_to") is not None
        ):
            metadata_dict["valid_until"] = metadata_dict["valid_to"]
        batch_id = batch_id or metadata_dict.get("batch_id")
        scope = scope or "project"
        if task_id and "task_id" not in metadata_dict:
            metadata_dict["task_id"] = task_id
        eval_context = dict(metadata_dict)
        eval_context.update(
            {
                "project_id": project_id,
                "canvas_id": canvas_id,
                "tenant_id": tenant_id,
                "user_id": user_id,
                "task_id": task_id,
                "source_id": source_id,
            }
        )
        if memory_type is not None:
            eval_context["memory_type"] = memory_type
        if file_sha256:
            eval_context["file_sha256"] = file_sha256
        if source_type:
            eval_context["source_type"] = source_type
        if batch_id:
            eval_context["batch_id"] = batch_id

        evaluation = self.write_evaluate(content, eval_context)
        if getattr(evaluation, "poison_reasons", None):
            metadata_dict["poison_risk"] = evaluation.poison_risk
            metadata_dict["poison_reasons"] = list(evaluation.poison_reasons)
            self._audit(
                "memory.poison.detected",
                tenant_id=tenant_id,
                user_id=user_id,
                resource_type="memory_candidate",
                resource_id=None,
                status="warning",
                detail={
                    "poison_reasons": list(evaluation.poison_reasons),
                    "poison_risk": evaluation.poison_risk,
                    "decision": evaluation.decision,
                },
            )
            if self.metrics_registry is not None:
                try:
                    self.metrics_registry.incr("memory.poison.detected")
                except Exception:
                    pass
        raw_text = content or ""
        empty_clean = CleanResult(text=raw_text, changed=False, pii_removed=[])

        if not evaluation.worthy:
            if evaluation.reason.startswith("safety_blocked"):
                self._audit(
                    "memory.safety.blocked",
                    tenant_id=tenant_id,
                    user_id=user_id,
                    resource_type="memory",
                    resource_id=None,
                    status="warning",
                    detail={
                        "categories": list(evaluation.safety_categories),
                        "reason": evaluation.reason,
                        "stage": "input",
                    },
                )
            result = self._skipped_result(
                evaluation,
                FilterResult(passed=False, reason=evaluation.reason),
                empty_clean,
                evaluation.reason,
            )
            self._record_write_event(
                tenant_id=tenant_id,
                user_id=user_id,
                task_id=task_id,
                batch_id=batch_id,
                memory_id=None,
                candidate_id=None,
                decision=evaluation.decision or DECISION_REJECT,
                reason=evaluation.reason,
            )
            return result

        filter_result = self.filter.filter(raw_text)
        if not filter_result.passed:
            return self._skipped_result(
                evaluation,
                filter_result,
                empty_clean,
                filter_result.reason or "filtered",
            )

        clean_result = self.cleaner.clean(raw_text)
        if not clean_result.text:
            return self._skipped_result(
                evaluation,
                FilterResult(passed=False, reason="empty_after_clean"),
                clean_result,
                "empty_after_clean",
            )

        cleaned_filter = self.filter.filter(clean_result.text)
        if not cleaned_filter.passed:
            return self._skipped_result(
                evaluation,
                cleaned_filter,
                clean_result,
                cleaned_filter.reason or "filtered_after_clean",
            )

        final_type = memory_type if memory_type in self.allowed_memory_types else evaluation.memory_type
        if final_type not in self.allowed_memory_types:
            final_type = PROJECT_MEMORY
        computed_quality = self.quality.score(clean_result.text, metadata_dict)
        final_quality = (
            _clamp(float(quality_score))
            if quality_score is not None
            else computed_quality
        )
        final_importance = (
            _clamp(float(importance))
            if importance is not None
            else evaluation.importance
        )

        if evaluation.decision == DECISION_QUARANTINE:
            candidate = self._create_candidate(
                tenant_id=tenant_id,
                user_id=user_id,
                project_id=project_id,
                canvas_id=canvas_id,
                memory_type=final_type,
                scope=evaluation.scope,
                title=title or evaluation.suggested_title,
                content=clean_result.text,
                importance=final_importance,
                confidence=evaluation.confidence,
                pollution_risk=evaluation.pollution_risk,
                ttl_at=evaluation.ttl_at,
                source_type=source_type,
                source_id=source_id,
                batch_id=batch_id,
                decision=DECISION_QUARANTINE,
                reason=evaluation.reason,
                metadata=metadata_dict,
            )
            self._record_write_event(
                tenant_id=tenant_id,
                user_id=user_id,
                task_id=task_id,
                batch_id=batch_id,
                memory_id=None,
                candidate_id=candidate["id"],
                decision=DECISION_QUARANTINE,
                reason=evaluation.reason,
            )
            self._audit(
                "memory.candidate.created",
                tenant_id=tenant_id,
                user_id=user_id,
                resource_type="memory_candidate",
                resource_id=candidate["id"],
                detail={
                    "decision": evaluation.decision,
                    "pollution_risk": evaluation.pollution_risk,
                    "confidence": evaluation.confidence,
                    "reason": evaluation.reason,
                },
            )
            return MemoryWriteResult(
                written=False,
                memory=None,
                evaluation=evaluation,
                filter=cleaned_filter,
                clean=clean_result,
                quality_score=final_quality,
                dedup=_unique_decision("quarantined"),
                skipped_reason=evaluation.reason,
                candidate=candidate,
                admission=evaluation,
            )

        memory_id = new_id("mem")
        dedup: DedupDecision | None = None
        if file_sha256:
            dedup = self.deduplicator.check_file(
                tenant_id,
                file_sha256,
                source_id=memory_id,
            )
        if dedup is None or dedup.decision == "unique":
            video_fingerprint = metadata_dict.get("video_fingerprint")
            if video_fingerprint:
                dedup = self.deduplicator.check_video_segment(
                    video_fingerprint,
                    tenant_id,
                    exclude_video_id=metadata_dict.get("video_id"),
                    source_id=memory_id,
                )
        explicit_supersedes = self._explicit_supersede_ids(metadata_dict)
        explicit_old_items: list[MemoryItem] = []
        for old_id in explicit_supersedes:
            old_item = self.store.get(old_id)
            if (
                old_item is not None
                and old_item.tenant_id == tenant_id
                and old_item.user_id == user_id
                and old_item.status == "active"
                and old_item.id not in {item.id for item in explicit_old_items}
            ):
                explicit_old_items.append(old_item)

        conflict_pairs: list[tuple[MemoryItem, float, str]] = []
        if dedup is None or dedup.decision == "unique":
            try:
                conflict_pairs = self._find_temporal_conflicts(
                    content=clean_result.text,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    project_id=project_id,
                    canvas_id=canvas_id,
                    memory_type=final_type,
                    allow_general=True,
                )
            except Exception:
                conflict_pairs = []
            if conflict_pairs and not explicit_old_items and (
                len(conflict_pairs) > 1
                or float(evaluation.confidence) < _CONFLICT_CONFIRM_CONFIDENCE
            ):
                conflict_metadata = dict(metadata_dict)
                conflict_metadata["temporal_conflicts"] = [
                    {
                        "memory_id": old_item.id,
                        "similarity": similarity,
                        "reason": reason_code,
                    }
                    for old_item, similarity, reason_code in conflict_pairs
                ]
                candidate = self._create_candidate(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    project_id=project_id,
                    canvas_id=canvas_id,
                    memory_type=final_type,
                    scope=evaluation.scope or scope,
                    title=title or evaluation.suggested_title,
                    content=clean_result.text,
                    importance=final_importance,
                    confidence=evaluation.confidence,
                    pollution_risk=evaluation.pollution_risk,
                    ttl_at=evaluation.ttl_at,
                    source_type=source_type,
                    source_id=source_id,
                    batch_id=batch_id,
                    decision=DECISION_QUARANTINE,
                    reason=_CONFLICT_REASON,
                    metadata=conflict_metadata,
                )
                self._record_write_event(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    task_id=task_id,
                    batch_id=batch_id,
                    memory_id=None,
                    candidate_id=candidate["id"],
                    decision=DECISION_QUARANTINE,
                    reason=_CONFLICT_REASON,
                )
                self._audit(
                    "memory.candidate.created",
                    tenant_id=tenant_id,
                    user_id=user_id,
                    resource_type="memory_candidate",
                    resource_id=candidate["id"],
                    detail={
                        "decision": DECISION_QUARANTINE,
                        "reason": _CONFLICT_REASON,
                        "conflict_count": len(conflict_pairs),
                    },
                )
                return MemoryWriteResult(
                    written=False,
                    memory=None,
                    evaluation=evaluation,
                    filter=cleaned_filter,
                    clean=clean_result,
                    quality_score=final_quality,
                    dedup=_unique_decision("temporal_conflict_quarantined"),
                    skipped_reason=_CONFLICT_REASON,
                    candidate=candidate,
                    admission=evaluation,
                    conflict={
                        "conflicts": [
                            {
                                "memory_id": old_item.id,
                                "similarity": similarity,
                                "reason": reason_code,
                            }
                            for old_item, similarity, reason_code in conflict_pairs
                        ]
                    },
                    timeline={
                        **self._timeline_status(),
                        "status": "conflict_quarantined",
                    },
                )
            if conflict_pairs or explicit_old_items:
                dedup = _unique_decision("temporal_supersede")
            else:
                dedup = self.deduplicator.check_memory(
                    clean_result.text,
                    tenant_id,
                    user_id,
                    project_id=project_id,
                    canvas_id=canvas_id,
                    memory_type=final_type,
                    source_id=memory_id,
                )

        if self.metrics_registry is not None and dedup is not None:
            try:
                self.metrics_registry.record_dedup(dedup.decision)
            except Exception:
                pass

        supersede_targets: list[tuple[MemoryItem, str, bool]] = []
        seen_supersede_ids: set[str] = set()
        for old_item in explicit_old_items:
            seen_supersede_ids.add(old_item.id)
            supersede_targets.append((old_item, "explicit_supersede", True))
        for old_item, similarity, reason_code in conflict_pairs:
            if old_item.id in seen_supersede_ids:
                continue
            seen_supersede_ids.add(old_item.id)
            supersede_targets.append((old_item, reason_code, False))

        status_map = {
            "duplicate": "duplicate",
            "suspected_duplicate": "suspected_duplicate",
            "unique": "active",
        }
        memory_status = status_map.get(dedup.decision, "active")
        duplicate_of = None
        similarity = None
        if dedup.decision != "unique":
            duplicate_of = dedup.duplicate_of_memory_id or dedup.candidate_id
            similarity = dedup.similarity

        embedding: list[float] = []
        try:
            embedding = self.vector_store.embed(clean_result.text)
        except Exception:
            embedding = []

        memory = self.store.create(
            id=memory_id,
            tenant_id=tenant_id,
            user_id=user_id,
            project_id=project_id,
            canvas_id=canvas_id,
            memory_type=final_type,
            scope=evaluation.scope or scope,
            title=title or evaluation.suggested_title,
            content=clean_result.text,
            importance=final_importance,
            confidence=evaluation.confidence,
            quality_score=final_quality,
            ttl_at=evaluation.ttl_at,
            status=memory_status,
            version=1,
            parent_memory_id=None,
            source_type=source_type,
            source_id=source_id,
            duplicate_of_memory_id=duplicate_of,
            similarity=similarity,
            metadata=metadata_dict,
            embedding=embedding,
            keywords=keywords,
            batch_id=batch_id,
            valid_time=(
                metadata_dict.get("valid_time")
                or metadata_dict.get("valid_from")
            ),
            transaction_time=iso_now(),
        )

        if dedup.decision != "duplicate":
            try:
                self.vector_store.upsert(
                    memory.id,
                    memory.content,
                    {
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "project_id": project_id,
                        "canvas_id": canvas_id,
                        "memory_type": final_type,
                        "status": memory_status,
                        "title": memory.title,
                        "valid_time": memory.valid_time,
                        "transaction_time": memory.transaction_time,
                        "created_at": memory.created_at,
                        "updated_at": memory.updated_at,
                    },
                    vector=embedding or None,
                )
            except Exception:
                pass

        if (
            self.backend is not None
            and getattr(self.backend, "sync_on_write", False)
            and memory.status == "active"
        ):
            try:
                self.backend.add(memory)
            except Exception as exc:
                self._audit(
                    "memory.backend.degraded",
                    tenant_id=tenant_id,
                    user_id=user_id,
                    resource_type="memory",
                    resource_id=memory.id,
                    status="warning",
                    detail={
                        "backend": type(self.backend).__name__,
                        "reason": type(exc).__name__,
                    },
                )

        resolved_source_type = source_type or ("artifact" if file_sha256 else None)
        resolved_source_id = source_id or (file_sha256 if file_sha256 else None)
        if resolved_source_type and resolved_source_id:
            self.store.add_lineage(
                tenant_id,
                child_type="memory",
                child_id=memory.id,
                parent_type=resolved_source_type,
                parent_id=resolved_source_id,
                relation="derived_from",
                depth=1,
                metadata={"source_type": resolved_source_type},
            )

        superseded_ids: list[str] = []
        for old_item, reason_code, is_explicit in supersede_targets:
            refreshed = self.store.get(old_item.id) or old_item
            if refreshed.status != "active":
                continue
            try:
                if self.timeline is not None:
                    self.timeline.supersede(
                        refreshed,
                        memory,
                        reason=reason_code,
                        conflict=not is_explicit,
                    )
                else:
                    apply_supersede(
                        self.store,
                        refreshed,
                        memory,
                        reason=reason_code,
                        conflict=not is_explicit,
                    )
                superseded_ids.append(refreshed.id)
            except Exception:
                try:
                    apply_supersede(
                        self.store,
                        refreshed,
                        memory,
                        reason=reason_code,
                        conflict=not is_explicit,
                    )
                    superseded_ids.append(refreshed.id)
                except Exception:
                    pass
            try:
                self.vector_store.delete(refreshed.id)
            except Exception:
                pass
        timeline_result = self._timeline_status()
        timeline_result.update(
            {
                "valid_time": memory.valid_time,
                "transaction_time": memory.transaction_time,
                "superseded_by": memory.superseded_by,
                "memory_status": memory.status,
            }
        )
        if superseded_ids:
            timeline_result["status"] = "supersedes_existing"
            timeline_result["superseded_memory_ids"] = superseded_ids
            self._audit(
                "memory.timeline.supersede",
                tenant_id=tenant_id,
                user_id=user_id,
                resource_type="memory",
                resource_id=memory.id,
                status="ok",
                detail={
                    "new_memory_id": memory.id,
                    "superseded_memory_ids": superseded_ids,
                },
            )
            self._bump_recall_version(tenant_id, user_id)
        else:
            timeline_result["status"] = "active"

        self._record_write_event(
            tenant_id=tenant_id,
            user_id=user_id,
            task_id=task_id,
            batch_id=batch_id,
            memory_id=memory.id,
            candidate_id=None,
            decision=DECISION_ACCEPT,
            reason=evaluation.reason,
        )
        self._bump_recall_version(tenant_id, user_id)

        self._audit(
            "memory.write",
            tenant_id=tenant_id,
            user_id=user_id,
            resource_type="memory",
            resource_id=memory.id,
            status="ok",
            detail={
                "memory_type": final_type,
                "decision": dedup.decision,
                "status": memory.status,
                "quality_score": final_quality,
                "trace_id": metadata_dict.get("trace_id"),
            },
        )
        return MemoryWriteResult(
            written=True,
            memory=memory,
            evaluation=evaluation,
            filter=cleaned_filter,
            clean=clean_result,
            quality_score=final_quality,
            dedup=dedup,
            skipped_reason=None,
            candidate=None,
            admission=evaluation,
            timeline=timeline_result,
            conflict=(
                {
                    "conflicts": [
                        {
                            "memory_id": old_item.id,
                            "similarity": similarity,
                            "reason": reason_code,
                        }
                        for old_item, similarity, reason_code in conflict_pairs
                    ]
                }
                if conflict_pairs
                else None
            ),
        )

    # ------------------------------------------------------------------
    # Version merge / forget
    # ------------------------------------------------------------------
    def update_merge(
        self,
        memory_id: str,
        new_content: str,
        tenant_id: str | None = None,
    ) -> MemoryItem:
        existing = self.store.get(memory_id)
        if existing is None:
            raise KeyError(f"memory not found: {memory_id}")
        if tenant_id is not None and existing.tenant_id != tenant_id:
            raise ValueError("tenant mismatch for memory update")

        cleaned_new = self.cleaner.clean(new_content or "").text.strip()
        if not cleaned_new:
            raise ValueError("new_content is empty")
        old_content = existing.content.strip()
        if old_content and old_content in cleaned_new:
            merged_content = cleaned_new
        else:
            merged_content = f"{old_content}\n{cleaned_new}".strip()

        embedding: list[float] = []
        try:
            embedding = self.vector_store.embed(merged_content)
        except Exception:
            embedding = []

        metadata = dict(existing.metadata)
        new_memory = self.store.create(
            id=new_id("mem"),
            tenant_id=existing.tenant_id,
            user_id=existing.user_id,
            project_id=existing.project_id,
            canvas_id=existing.canvas_id,
            memory_type=existing.memory_type,
            scope=existing.scope,
            title=existing.title,
            content=merged_content,
            importance=existing.importance,
            confidence=existing.confidence,
            quality_score=self.quality.score(merged_content, metadata),
            ttl_at=existing.ttl_at,
            status="active",
            version=existing.version + 1,
            parent_memory_id=existing.id,
            source_type=existing.source_type,
            source_id=existing.source_id,
            duplicate_of_memory_id=None,
            similarity=None,
            metadata=metadata,
            embedding=embedding,
            valid_time=iso_now(),
            transaction_time=iso_now(),
        )

        self.backend.update(
            existing.id,
            existing.content,
            status="superseded",
            superseded_by=new_memory.id,
            transaction_time=iso_now(),
        )
        try:
            if self.timeline is not None:
                self.timeline.supersede(
                    existing, new_memory, reason="update_merge", conflict=False
                )
            else:
                apply_supersede(
                    self.store, existing, new_memory, reason="update_merge"
                )
        except Exception:
            pass
        self._bump_recall_version(existing.tenant_id, existing.user_id)
        self.store.add_lineage(
            existing.tenant_id,
            child_type="memory",
            child_id=new_memory.id,
            parent_type="memory",
            parent_id=existing.id,
            relation="version_of",
            depth=1,
            metadata={"from_version": existing.version, "to_version": new_memory.version},
        )
        try:
            self.vector_store.delete(existing.id)
        except Exception:
            pass
        try:
            self.vector_store.upsert(
                new_memory.id,
                new_memory.content,
                {
                    "tenant_id": new_memory.tenant_id,
                    "user_id": new_memory.user_id,
                    "project_id": new_memory.project_id,
                    "canvas_id": new_memory.canvas_id,
                    "memory_type": new_memory.memory_type,
                    "status": new_memory.status,
                    "title": new_memory.title,
                    "valid_time": new_memory.valid_time,
                    "transaction_time": new_memory.transaction_time,
                    "created_at": new_memory.created_at,
                    "updated_at": new_memory.updated_at,
                },
            )
        except Exception:
            pass

        self._audit(
            "memory.update_merge",
            tenant_id=existing.tenant_id,
            user_id=existing.user_id,
            resource_type="memory",
            resource_id=new_memory.id,
            status="ok",
            detail={
                "parent_memory_id": existing.id,
                "from_version": existing.version,
                "to_version": new_memory.version,
                "trace_id": metadata.get("trace_id"),
            },
        )
        return new_memory

    def forget(self, memory_id: str, tenant_id: str | None = None) -> MemoryItem:
        existing = self.store.get(memory_id)
        if existing is None:
            raise KeyError(f"memory not found: {memory_id}")
        if tenant_id is not None and existing.tenant_id != tenant_id:
            raise ValueError("tenant mismatch for memory forget")
        forgotten = self.backend.delete(memory_id)
        forgotten = self.store.update(memory_id, ttl_at=iso_now())
        self._bump_recall_version(existing.tenant_id, existing.user_id)
        try:
            self.vector_store.delete(memory_id)
        except Exception:
            pass
        self._audit(
            "memory.forget",
            tenant_id=existing.tenant_id,
            user_id=existing.user_id,
            resource_type="memory",
            resource_id=memory_id,
            status="ok",
            detail={"previous_status": existing.status},
        )
        return forgotten

    def list_candidates(
        self, tenant_id: str, status: str = "pending", limit: int = 50
    ) -> list[dict[str, Any]]:
        self.db.execute(
            """
            UPDATE memory_candidate
               SET status = 'expired', updated_at = ?
             WHERE tenant_id = ? AND status = 'pending'
               AND ttl_at IS NOT NULL AND ttl_at < ?
            """,
            (iso_now(), tenant_id, iso_now()),
        )
        rows = self.db.fetchall(
            """
            SELECT * FROM memory_candidate
             WHERE tenant_id = ? AND status = ?
             ORDER BY created_at DESC LIMIT ?
            """,
            (tenant_id, status, max(1, min(int(limit), 500))),
        )
        for row in rows:
            row["metadata"] = _safe_json(row.pop("metadata_json", None), {})
            row["keywords"] = _safe_json(row.pop("keywords_json", None), [])
        return rows

    def promote_candidate(
        self, candidate_id: str, tenant_id: str | None = None
    ) -> MemoryItem:
        row = self.db.fetchone(
            "SELECT * FROM memory_candidate WHERE id = ?", (candidate_id,)
        )
        if not row:
            raise KeyError(f"memory candidate not found: {candidate_id}")
        if tenant_id is not None and row["tenant_id"] != tenant_id:
            raise ValueError("tenant mismatch for candidate promotion")
        candidate_metadata = _safe_json(row.get("metadata_json"), {})
        try:
            candidate_poison_risk = float(row.get("pollution_risk") or 0.0)
        except (TypeError, ValueError):
            candidate_poison_risk = 0.0
        if candidate_metadata.get("poison_reasons") or candidate_poison_risk >= 0.9:
            raise ValueError("poisoned candidate cannot be promoted")
        if row["status"] == "promoted" and row.get("promoted_memory_id"):
            promoted = self.store.get(row["promoted_memory_id"])
            if promoted:
                return promoted
        metadata = _safe_json(row.get("metadata_json"), {})
        metadata["promoted_from_candidate"] = candidate_id
        memory = self.store.create(
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            project_id=row.get("project_id"),
            canvas_id=row.get("canvas_id"),
            memory_type=row.get("memory_type") or PROJECT_MEMORY,
            scope=row.get("scope") or "project",
            title=row.get("title") or "",

            content=row["content"],
            importance=float(row.get("importance") or 0.5),
            confidence=float(row.get("confidence") or 0.5),
            quality_score=float(row.get("confidence") or 0.5),
            ttl_at=row.get("ttl_at"),
            status="active",
            version=1,
            source_type=row.get("source_type"),
            source_id=row.get("source_id"),
            metadata=metadata,
            batch_id=row.get("batch_id"),
        )
        try:
            self.vector_store.upsert(
                memory.id,
                memory.content,
                {
                    "tenant_id": memory.tenant_id,
                    "user_id": memory.user_id,
                    "project_id": memory.project_id,
                    "canvas_id": memory.canvas_id,
                    "memory_type": memory.memory_type,
                    "status": "active",
                    "valid_time": memory.valid_time,
                    "transaction_time": memory.transaction_time,
                    "created_at": memory.created_at,
                    "updated_at": memory.updated_at,
                },
            )
        except Exception:
            pass
        if self.backend is not None and getattr(
            self.backend, "sync_on_write", False
        ):
            try:
                self.backend.add(memory)
            except Exception:
                pass
        self.db.execute(
            """
            UPDATE memory_candidate
               SET status = 'promoted', promoted_memory_id = ?, updated_at = ?
             WHERE id = ?
            """,
            (memory.id, iso_now(), candidate_id),
        )
        self._bump_recall_version(row["tenant_id"], row["user_id"])
        self.store.add_lineage(
            row["tenant_id"],
            child_type="memory",
            child_id=memory.id,
            parent_type="memory_candidate",
            parent_id=candidate_id,
            relation="promoted_from",
            depth=1,
            metadata={"candidate_reason": row.get("reason")},
        )
        self._record_write_event(
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            task_id=(metadata.get("task_id") if isinstance(metadata, dict) else None),
            batch_id=row.get("batch_id"),
            memory_id=memory.id,
            candidate_id=candidate_id,
            decision="promote",
            reason="manual_or_user_promotion",
        )
        self._audit(
            "memory.candidate.promote",
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            resource_type="memory",
            resource_id=memory.id,
            detail={"candidate_id": candidate_id},
        )
        return memory

    def revoke_writes(
        self,
        *,
        tenant_id: str | None = None,
        task_id: str | None = None,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        conditions = []
        params: list[Any] = []
        if tenant_id is not None:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        if task_id is not None:
            conditions.append("(source_id = ? OR metadata_json LIKE ?)")
            params.extend([task_id, f'%"{task_id}"%'])
        if batch_id is not None:
            conditions.append("batch_id = ?")
            params.append(batch_id)
        if not conditions:
            raise ValueError("tenant_id, task_id or batch_id is required")
        where = " AND ".join(conditions)
        memories = self.db.fetchall(f"SELECT id, tenant_id, user_id FROM memory_item WHERE {where}", params)
        revoked = 0
        for item in memories:
            if item["tenant_id"]:
                try:
                    self.backend.delete(item["id"])
                except Exception:
                    self.db.execute(
                        "UPDATE memory_item SET status = 'forgotten', ttl_at = ?, updated_at = ? WHERE id = ?",
                        (iso_now(), iso_now(), item["id"]),
                    )
                revoked += 1
        candidate_conditions = []
        candidate_params: list[Any] = []
        if tenant_id is not None:
            candidate_conditions.append("tenant_id = ?")
            candidate_params.append(tenant_id)
        if task_id is not None:
            candidate_conditions.append("source_id = ?")
            candidate_params.append(task_id)
        if batch_id is not None:
            candidate_conditions.append("batch_id = ?")
            candidate_params.append(batch_id)
        candidate_where = " AND ".join(candidate_conditions) if candidate_conditions else "1 = 0"
        self.db.execute(
            f"UPDATE memory_candidate SET status = 'rejected', updated_at = ? WHERE {candidate_where}",
            [iso_now(), *candidate_params],
        )
        self._record_write_event(
            tenant_id=tenant_id or "unknown",
            user_id="system",
            task_id=task_id,
            batch_id=batch_id,
            memory_id=None,
            candidate_id=None,
            decision="revoke",
            reason="batch_or_task_revoke",
        )
        return {
            "revoked_memory_count": revoked,
            "task_id": task_id,
            "batch_id": batch_id,
        }

    def metrics(self, tenant_id: str) -> dict[str, Any]:
        events = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM memory_write_event WHERE tenant_id = ?",
            (tenant_id,),
        )["total"]
        rejects = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM memory_write_event WHERE tenant_id = ? AND decision = 'reject'",
            (tenant_id,),
        )["total"]
        candidates = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM memory_candidate WHERE tenant_id = ?",
            (tenant_id,),
        )["total"]
        promoted = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM memory_candidate WHERE tenant_id = ? AND status = 'promoted'",
            (tenant_id,),
        )["total"]
        conflicts = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM dedup_relation WHERE tenant_id = ? AND decision IN ('duplicate', 'suspected_duplicate')",
            (tenant_id,),
        )["total"]
        memories = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM memory_item WHERE tenant_id = ?",
            (tenant_id,),
        )["total"]
        forgotten = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM memory_item WHERE tenant_id = ? AND status = 'forgotten'",
            (tenant_id,),
        )["total"]
        return {
            "tenant_id": tenant_id,
            "write_attempts": events,
            "write_rejection_rate": round(rejects / events, 4) if events else 0.0,
            "quarantine_promotion_rate": round(promoted / candidates, 4) if candidates else 0.0,
            "conflict_rate": round(conflicts / events, 4) if events else 0.0,
            "user_deletion_rate": round(forgotten / memories, 4) if memories else 0.0,
            "counts": {
                "rejects": rejects,
                "candidates": candidates,
                "promoted": promoted,
                "conflicts": conflicts,
                "memories": memories,
                "forgotten": forgotten,
            },
        }

    # ------------------------------------------------------------------
    # V3 feedback / decay / lineage
    # ------------------------------------------------------------------
    def feedback(
        self,
        task_id: str,
        feedback: str,
        memory_id: str | None = None,
        tenant_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized = (feedback or "").strip().lower()
        if normalized not in _FEEDBACK_DELTA:
            raise ValueError("feedback must be one of: adopted, corrected, rejected")

        detail_data = dict(detail or {})
        memory_ids: list[str] = []
        if memory_id:
            memory_ids.append(memory_id)
        extra_ids = detail_data.get("memory_ids")
        if isinstance(extra_ids, (list, tuple)):
            for extra_id in extra_ids:
                if isinstance(extra_id, str) and extra_id not in memory_ids:
                    memory_ids.append(extra_id)

        resolved_tenant = tenant_id
        if resolved_tenant is None and memory_ids:
            first = self.store.get(memory_ids[0])
            if first is not None:
                resolved_tenant = first.tenant_id

        if not memory_ids and task_id:
            conditions = ["source_id = ?"]
            params: list[Any] = [task_id]
            if resolved_tenant is not None:
                conditions.append("tenant_id = ?")
                params.append(resolved_tenant)
            rows = self.db.fetchall(
                f"""
                SELECT id FROM memory_item
                 WHERE {' AND '.join(conditions)}
                """,
                params,
            )
            memory_ids = [row["id"] for row in rows]

        if resolved_tenant is None:
            resolved_tenant = "unknown"

        delta = _FEEDBACK_DELTA[normalized]
        confidence_delta = FEEDBACK_EFFECTS[normalized]["confidence"]
        adjustments: list[dict[str, Any]] = []
        for target_id in memory_ids:
            item = self.store.get(target_id)
            if item is None:
                continue
            if item.tenant_id != resolved_tenant:
                continue
            before = item.importance
            effect = apply_feedback_effect(item, normalized, detail_data)
            updated_item = self.store.update(
                target_id,
                importance=effect["importance"],
                confidence=effect["confidence"],
                metadata=effect["metadata"],
            )
            after = updated_item.importance
            adjustments.append(
                {
                    "memory_id": target_id,
                    "before": before,
                    "after": after,
                    "delta": round(after - before, 4),
                    "confidence_before": effect["confidence_before"],
                    "confidence_after": effect["confidence"],
                    "confidence_delta": effect["confidence_delta"],
                    "feedback_count": effect["feedback_count"],
                    "negative_feedback": effect["negative_feedback"],
                    "negative_active": bool(effect["negative_active"]),
                }
            )

        detail_data.setdefault("memory_ids", memory_ids)
        detail_data["adjustments"] = adjustments
        stored = self.store.add_feedback(
            tenant_id=resolved_tenant,
            task_id=task_id,
            feedback=normalized,
            memory_id=memory_id,
            detail=detail_data,
        )

        self._audit(
            "memory.feedback",
            tenant_id=resolved_tenant,
            user_id="memory-feedback",
            resource_type="memory_feedback",
            resource_id=stored["id"],
            status="ok",
            detail={
                "task_id": task_id,
                "feedback": normalized,
                "adjusted_count": len(adjustments),
            },
        )
        return {
            "feedback_id": stored["id"],
            "task_id": task_id,
            "feedback": normalized,
            "memory_id": memory_id,
            "memory_ids": memory_ids,
            "adjustment": delta,
            "delta": delta,
            "adjustments": adjustments,
            "adjusted_count": len(adjustments),
            "count": len(adjustments),
            "memory_count": len(memory_ids),
            "updated": len(adjustments),
            "confidence_adjustment": confidence_delta,
            "confidence_delta": confidence_delta,
            "effects": {"importance": delta, "confidence": confidence_delta},
            "negative_feedback_threshold": {
                "count": 3,
                "confidence": 0.7,
                "ttl_days": 30,
            },
        }

    def revoke_negative_feedback(
        self,
        memory_id: str,
        tenant_id: str | None = None,
        reason: str = "manual_revoke",
    ) -> MemoryItem:
        item = self.store.get(memory_id)
        if item is None:
            raise KeyError(f"memory not found: {memory_id}")
        if tenant_id is not None and item.tenant_id != tenant_id:
            raise ValueError("tenant mismatch for negative feedback revoke")
        metadata = dict(item.metadata or {})
        negative = metadata.get("negative_feedback")
        if isinstance(negative, dict):
            negative = dict(negative)
            negative.update(
                {
                    "active": False,
                    "revoked": True,
                    "revoked_at": iso_now(),
                    "revoked_reason": reason,
                    "reject_count": 0,
                    "confidence_total": 0.0,
                    "negative_confidence": 0.0,
                }
            )
            metadata["negative_feedback"] = negative
        updated = self.store.update(memory_id, metadata=metadata)
        self._audit(
            "memory.feedback.revoke",
            tenant_id=item.tenant_id,
            user_id=item.user_id,
            resource_type="memory",
            resource_id=memory_id,
            status="ok",
            detail={"reason": reason},
        )
        return updated

    def apply_decay(
        self,
        tenant_id: str | None = None,
        *,
        force: bool = False,
        now: Any = None,
        ttl_days: int | None = None,
        inactive_days: int | None = None,
        low_importance: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        effective_ttl_days = int(ttl_days or self.decay_ttl_days)
        effective_low = (
            DEFAULT_LOW_IMPORTANCE
            if low_importance is None
            else float(low_importance)
        )
        if not self.decay_enabled and not force:
            return {
                "enabled": False,
                "scanned": 0,
                "decayed": 0,
                "memory_ids": [],
                "reasons": {},
                "ttl_days": effective_ttl_days,
                "low_importance_threshold": effective_low,
                "soft_delete": True,
                "dry_run": bool(dry_run),
                "skipped_reason": "decay_disabled",
            }
        result = run_memory_decay(
            self.db,
            self.store,
            self.vector_store,
            tenant_id=tenant_id,
            now=now,
            ttl_days=effective_ttl_days,
            inactive_days=inactive_days,
            low_importance=effective_low,
            dry_run=dry_run,
            audit=self.audit,
        )
        result["enabled"] = bool(self.decay_enabled)
        return result

    def run_decay(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.apply_decay(*args, **kwargs)

    def decay_memories(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.apply_decay(*args, **kwargs)

    def get_lineage(
        self, memory_id: str, tenant_id: str | None = None
    ) -> list[dict[str, Any]]:
        item = self.store.get(memory_id)
        if item is None:
            return []
        if tenant_id is not None and item.tenant_id != tenant_id:
            return []
        return self._memory_lineage(item.tenant_id, memory_id)

    def get_memory(
        self, memory_id: str, tenant_id: str | None = None
    ) -> MemoryItem | None:
        item = self.store.get(memory_id)
        if item is None:
            return None
        if tenant_id is not None and item.tenant_id != tenant_id:
            return None
        return item

    def review_dedup(
        self,
        relation_id: str,
        decision: str,
        note: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any] | None:
        if tenant_id is not None:
            get_relation = getattr(self.store, "get_dedup_relation", None)
            if callable(get_relation):
                relation = get_relation(relation_id)
                if not relation or relation.get("tenant_id") != tenant_id:
                    return None
        return self.deduplicator.review(relation_id, decision, note)

