from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.capabilities.memory.memory.decay import decay_reason
from app.capabilities.memory.memory.feedback import (
    NEGATIVE_FEEDBACK_CONFIDENCE_THRESHOLD,
    NEGATIVE_FEEDBACK_THRESHOLD,
    apply_feedback_effect,
    negative_feedback_active,
)
from app.core.config.settings import Settings, get_settings
from app.domain.models.memory import MemoryItem, MemorySearchHit
from app.domain.policies.timeline import (
    apply_supersede,
    conflict_similarity,
    detect_temporal_conflicts,
    matches_transaction_time,
    matches_valid_time,
    subject_slot,
)
from app.infrastructure.memory.reranker import ApiReranker, LocalReranker
from app.infrastructure.memory.timeline_adapter import (
    GraphitiTimelineAdapter,
    LocalTimelineAdapter,
)
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.memory_store import MemoryStore
from app.infrastructure.vector.qdrant import (
    QdrantVectorStore,
    build_qdrant_filter,
)
from app.infrastructure.vector.store import SqliteVectorStore


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=Path(__file__).resolve().parents[2] / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def _store(tmp_path: Path) -> tuple[Database, MemoryStore, SqliteVectorStore]:
    db = Database(tmp_path / "mem.sqlite")
    db.init_schema()
    store = MemoryStore(db)
    return db, store, SqliteVectorStore(db)


def _item(item_id: str, content: str, **fields) -> MemoryItem:
    base = dict(
        id=item_id,
        tenant_id="tenant_demo",
        user_id="user_demo",
        project_id="project_demo",
        canvas_id="canvas_demo",
        memory_type="user_profile",
        content=content,
        title=content[:10],
    )
    base.update(fields)
    return MemoryItem(**base)


def test_v3_settings_defaults_stay_local(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.memory_timeline_backend == "mock"
    assert settings.hybrid_recall_enabled is True
    assert settings.reranker_backend == "mock"
    assert settings.memory_decay_enabled is False
    assert settings.memory_decay_ttl_days == 90
    assert settings.graphiti_endpoint is None
    assert settings.graphiti_api_key is None
    assert settings.qdrant_url is None
    assert settings.qdrant_api_key is None
    assert settings.reranker_api_key is None
    assert settings.reranker_base_url is None


def test_v3_settings_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_MEMORY_TIMELINE_BACKEND", "graphiti")
    monkeypatch.setenv("MEMORY_GATEWAY_HYBRID_RECALL_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_RERANKER_BACKEND", "api")
    monkeypatch.setenv("MEMORY_GATEWAY_MEMORY_DECAY_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_MEMORY_DECAY_TTL_DAYS", "7")
    monkeypatch.setenv("GRAPHITI_ENDPOINT", "http://127.0.0.1:9/graphiti")
    monkeypatch.setenv("GRAPHITI_API_KEY", "unit-graphiti-key")
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("QDRANT_API_KEY", "unit-qdrant-key")
    monkeypatch.setenv("RERANKER_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("RERANKER_API_KEY", "unit-reranker-key")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.memory_timeline_backend == "graphiti"
        assert settings.hybrid_recall_enabled is False
        assert settings.reranker_backend == "api"
        assert settings.memory_decay_enabled is True
        assert settings.memory_decay_ttl_days == 7
        assert settings.graphiti_endpoint == "http://127.0.0.1:9/graphiti"
        assert settings.graphiti_api_key == "unit-graphiti-key"
        assert settings.qdrant_url == "http://127.0.0.1:9"
        assert settings.qdrant_api_key == "unit-qdrant-key"
        assert settings.reranker_base_url == "http://127.0.0.1:9"
        assert settings.reranker_api_key == "unit-reranker-key"
    finally:
        get_settings.cache_clear()


def test_temporal_slot_conflict_and_exact_duplicate_skip() -> None:
    assert subject_slot("我喜欢红色风衣") == ("preference", "喜欢")
    assert subject_slot("项目主色调是红色") == ("is", "项目主色调")
    old = _item("mem_old", "我喜欢红色风衣和雨夜霓虹。")
    conflicts = detect_temporal_conflicts(
        "我喜欢蓝色风衣和清晨港口。", "user_profile", [old]
    )
    assert conflicts and conflicts[0][0].id == "mem_old"
    assert conflict_similarity(old.content, "我喜欢蓝色风衣和清晨港口。") > 0

    identical = detect_temporal_conflicts(
        old.content, "user_profile", [old]
    )
    assert identical == []


def test_local_timeline_supersede_marks_without_physical_delete(tmp_path: Path) -> None:
    _db, store, _vector = _store(tmp_path)
    old = store.create(
        id="mem_old",
        tenant_id="tenant_demo",
        user_id="user_demo",
        memory_type="user_profile",
        content="我喜欢红色风衣",
        valid_time="2026-01-01T00:00:00+00:00",
    )
    new = store.create(
        id="mem_new",
        tenant_id="tenant_demo",
        user_id="user_demo",
        memory_type="user_profile",
        content="我喜欢蓝色风衣",
        valid_time="2026-02-01T00:00:00+00:00",
    )
    adapter = LocalTimelineAdapter(store)
    updated = adapter.supersede(old, new, reason="same_preference_slot:喜欢", conflict=True)
    assert updated.status == "superseded"
    assert updated.superseded_by == new.id
    assert updated.metadata["valid_until"] == new.valid_time
    assert updated.metadata["timeline"]["conflict"] is True
    assert store.get(old.id) is not None
    assert store.get(old.id).content == "我喜欢红色风衣"
    lineage = store.list_lineage("tenant_demo", "memory", new.id)
    assert any(edge["relation"] == "supersedes" for edge in lineage)
    old_lineage = store.list_lineage("tenant_demo", "memory", old.id)
    assert any(edge["relation"] == "superseded_by" for edge in old_lineage)
    status = adapter.status()
    assert status["degraded"] is False and status["backend"] == "local"


def test_apply_supersede_helper_is_idempotent_for_update_merge(tmp_path: Path) -> None:
    _db, store, _vector = _store(tmp_path)
    old = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="旧内容",
        id="mem_old",
    )
    new = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="新内容",
        id="mem_new",
    )
    apply_supersede(store, old, new, reason="update_merge")
    again = apply_supersede(store, store.get(old.id), new, reason="update_merge")
    assert again.status == "superseded" and again.superseded_by == new.id
    assert store.get(old.id) is not None


def test_graphiti_timeline_missing_config_degrades_but_local_fields_work(
    tmp_path: Path,
) -> None:
    _db, store, _vector = _store(tmp_path)
    old = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="旧偏好",
        id="mem_old", memory_type="user_profile",
    )
    new = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="新偏好",
        id="mem_new", memory_type="user_profile",
    )
    adapter = GraphitiTimelineAdapter(store)
    assert adapter.degraded is True
    assert adapter.degradation_reason == "missing_credentials:graphiti"
    updated = adapter.supersede(old, new)
    assert updated.status == "superseded" and updated.superseded_by == new.id
    assert store.get(old.id) is not None


class _FailingGraphitiClient:
    def request(self, method, url, **kwargs):
        raise RuntimeError("graphiti down secret-unit-key")


class _OKGraphitiClient:
    def __init__(self) -> None:
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return SimpleNamespace(status_code=200)


def test_graphiti_timeline_success_and_failure_fallback(tmp_path: Path) -> None:
    _db, store, _vector = _store(tmp_path)
    old = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="旧偏好",
        id="mem_old", memory_type="user_profile",
    )
    new = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="新偏好",
        id="mem_new", memory_type="user_profile",
    )
    client = _OKGraphitiClient()
    adapter = GraphitiTimelineAdapter(
        store,
        endpoint="http://127.0.0.1:9/graphiti",
        api_key="unit-key",
        client=client,
    )
    assert adapter.degraded is False
    adapter.supersede(old, new, reason="test")
    assert adapter.degraded is False
    assert client.calls and client.calls[0][2]["json"]["event"] == "memory.supersede"
    assert "Authorization" in client.calls[0][2]["headers"]

    old2 = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="旧偏好2",
        id="mem_old2", memory_type="user_profile",
    )
    new2 = store.create(
        tenant_id="tenant_demo", user_id="user_demo", content="新偏好2",
        id="mem_new2", memory_type="user_profile",
    )
    failing = GraphitiTimelineAdapter(
        store,
        endpoint="http://127.0.0.1:9/graphiti",
        api_key="secret-unit-key",
        client=_FailingGraphitiClient(),
    )
    updated = failing.supersede(old2, new2)
    assert updated.status == "superseded" and updated.superseded_by == new2.id
    assert failing.degraded is True
    assert "secret-unit-key" not in (failing.degradation_reason or "")
    assert store.get(old2.id) is not None


def _hit(item_id: str, content: str, score: float) -> MemorySearchHit:
    return MemorySearchHit(
        memory=_item(item_id, content),
        score=score,
    )


def test_local_reranker_prefers_lexical_match_and_limits_top_k() -> None:
    hits = [
        _hit("mem_b", "夏季冷色灯光方案", 0.6),
        _hit("mem_a", "冬季暖色灯光方案", 0.6),
        _hit("mem_c", "无关内容", 0.7),
    ]
    reranked = LocalReranker().rerank("冬季 暖色 灯光", hits, top_k=2)
    assert len(reranked) == 2
    assert reranked[0].memory.id == "mem_a"
    assert all(hit.rerank_score is not None for hit in reranked)
    assert reranked[0].rerank_score >= reranked[1].rerank_score


class _FailingRerankerClient:
    def post(self, url, **kwargs):
        raise RuntimeError("reranker down")


class _OKRerankerClient:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: self.payload)


def test_api_reranker_missing_credentials_and_failure_fall_back() -> None:
    hits = [_hit("mem_b", "无关内容", 0.7), _hit("mem_a", "冬季暖色灯光", 0.6)]
    degraded = ApiReranker()
    assert degraded.degraded is True
    assert degraded.degradation_reason == "missing_credentials:reranker"
    result = degraded.rerank("冬季 灯光", hits, top_k=2)
    assert result[0].memory.id == "mem_a"

    failing = ApiReranker(
        "http://127.0.0.1:9", "unit-reranker-key", client=_FailingRerankerClient()
    )
    assert failing.degraded is False
    result = failing.rerank("冬季 灯光", hits, top_k=2)
    assert failing.degraded is True
    assert failing.degradation_reason
    assert "unit-reranker-key" not in failing.degradation_reason
    assert result[0].memory.id == "mem_a"


def test_api_reranker_uses_scores_when_available() -> None:
    hits = [_hit("mem_a", "冬季暖色灯光", 0.6), _hit("mem_b", "夏季冷色灯光", 0.6)]
    client = _OKRerankerClient(
        {
            "results": [
                {"index": 1, "relevance_score": 0.95},
                {"index": 0, "relevance_score": 0.1},
            ]
        }
    )
    reranker = ApiReranker(
        "http://127.0.0.1:9", "unit-key", client=client
    )
    result = reranker.rerank("灯光", hits, top_k=2)
    assert [hit.memory.id for hit in result] == ["mem_b", "mem_a"]
    assert result[0].rerank_score == 0.95
    assert client.calls


def test_qdrant_filter_builder_supports_scope_and_time_range() -> None:
    built = build_qdrant_filter(
        {
            "tenant_id": "tenant_demo",
            "user_id": "user_demo",
            "project_id": "project_demo",
            "canvas_id": "canvas_demo",
            "memory_type": "project_memory",
            "time_range": {
                "start": "2026-01-01T00:00:00+00:00",
                "end": "2026-12-31T00:00:00+00:00",
            },
        }
    )
    assert built is not None
    conditions = built["must"]
    by_key = {entry["key"]: entry for entry in conditions}
    for key in (
        "tenant_id",
        "user_id",
        "project_id",
        "canvas_id",
        "memory_type",
    ):
        assert by_key[key]["match"]["value"]
    range_entry = by_key["updated_at_ts"]["range"]
    assert isinstance(range_entry["gte"], float)
    assert isinstance(range_entry["lte"], float)
    assert "gte" in range_entry and "lte" in range_entry

    types_filter = build_qdrant_filter({"memory_types": ["a", "b"]})
    assert types_filter["must"][0]["match"]["any"] == ["a", "b"]
    assert build_qdrant_filter(None) is None


class _FakeQdrantClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, dict]] = []
        self.points: dict[str, SimpleNamespace] = {}

    def collection_exists(self, name: str) -> bool:
        return True

    def upsert(self, **kwargs):
        self.calls.append(("upsert", kwargs))
        if self.fail:
            raise RuntimeError("qdrant down")
        for point in kwargs["points"]:
            point_id = point["id"] if isinstance(point, dict) else point.id
            payload = point["payload"] if isinstance(point, dict) else point.payload
            self.points[point_id] = SimpleNamespace(
                id=point_id, payload=payload, score=0.9
            )

    def search(self, **kwargs):
        self.calls.append(("search", kwargs))
        if self.fail:
            raise RuntimeError("qdrant down")
        return list(self.points.values())

    def scroll(self, **kwargs):
        self.calls.append(("scroll", kwargs))
        if self.fail:
            raise RuntimeError("qdrant down")
        return list(self.points.values()), None

    def delete(self, **kwargs):
        self.calls.append(("delete", kwargs))
        if self.fail:
            raise RuntimeError("qdrant down")


def test_qdrant_adapter_uses_lazy_client_and_fallback(tmp_path: Path) -> None:
    db = Database(tmp_path / "q.sqlite")
    db.init_schema()
    fallback = SqliteVectorStore(db)
    db.execute(
        "INSERT INTO vector_index (id, tenant_id, text, vector_json, metadata_json, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            "mem_fallback",
            "tenant_demo",
            "fallback content",
            json.dumps([1.0] + [0.0] * 95),
            json.dumps({"tenant_id": "tenant_demo"}),
            "2026-01-01T00:00:00+00:00",
        ),
    )
    client = _FakeQdrantClient()
    store = QdrantVectorStore(
        "http://127.0.0.1:9", "unit-key", client=client, fallback=fallback
    )
    store.upsert(
        "mem_q",
        "rainy shanghai red coat",
        {"tenant_id": "tenant_demo", "project_id": "p1"},
    )
    assert any(call[0] == "upsert" and call[1]["collection_name"] == "memory_gateway" for call in client.calls)
    search_hits = store.search(
        "rainy shanghai red coat",
        top_k=5,
        filters={"tenant_id": "tenant_demo"},
    )
    assert search_hits and search_hits[0].item_id == "mem_q"
    assert search_hits[0].metadata["tenant_id"] == "tenant_demo"
    filter_hits = store.filter_search(
        {
            "tenant_id": "tenant_demo",
            "memory_type": "project_memory",
            "time_range": ["2020-01-01T00:00:00+00:00", "2030-01-01T00:00:00+00:00"],
        },
        top_k=5,
    )
    assert filter_hits
    scroll_call = [call for call in client.calls if call[0] == "scroll"][-1]
    assert scroll_call[1]["scroll_filter"] is not None
    store.delete("mem_q")
    assert any(call[0] == "delete" for call in client.calls)
    assert store.degraded is False

    # Failures delegate to the sqlite fallback and mark degraded.
    failing = QdrantVectorStore(
        "http://127.0.0.1:9",
        "unit-key",
        client=_FakeQdrantClient(fail=True),
        fallback=fallback,
    )
    failing.upsert("mem_x", "fallback content", {"tenant_id": "tenant_demo"})
    assert failing.degraded is True
    assert failing.degradation_reason
    hits = failing.search(
        "fallback content", top_k=5, filters={"tenant_id": "tenant_demo"}
    )
    assert any(hit.item_id == "mem_fallback" for hit in hits)


def test_qdrant_adapter_missing_config_degrades(tmp_path: Path) -> None:
    db = Database(tmp_path / "q2.sqlite")
    db.init_schema()
    fallback = SqliteVectorStore(db)
    store = QdrantVectorStore(None, None, fallback=fallback)
    assert store.degraded is True
    assert store.degradation_reason == "missing_config:QDRANT_URL"
    store.upsert("mem_1", "hello", {"tenant_id": "tenant_demo"})
    assert store.filter_search({"tenant_id": "tenant_demo"})
    assert store.degraded is True


def test_feedback_thresholds_revoke_and_expiry() -> None:
    item = _item("mem_fb", "记忆内容", confidence=0.8, importance=0.5)
    first = apply_feedback_effect(item, "rejected")
    assert first["negative_active"] is False
    state = first["negative_feedback"]
    assert state["reject_count"] == 1
    one = item.model_copy(
        update={
            "importance": first["importance"],
            "confidence": first["confidence"],
            "metadata": first["metadata"],
        }
    )
    assert negative_feedback_active(one) is False

    current = one
    for _ in range(NEGATIVE_FEEDBACK_THRESHOLD - 1):
        effect = apply_feedback_effect(
            current, "rejected", {"confidence": 0.95}
        )
        current = current.model_copy(
            update={
                "importance": effect["importance"],
                "confidence": effect["confidence"],
                "metadata": effect["metadata"],
            }
        )
    state = current.metadata["negative_feedback"]
    assert state["reject_count"] == NEGATIVE_FEEDBACK_THRESHOLD
    assert state["negative_confidence"] >= NEGATIVE_FEEDBACK_CONFIDENCE_THRESHOLD
    assert state["active"] is True
    assert negative_feedback_active(current) is True

    revoked = apply_feedback_effect(current, "adopted")
    assert revoked["negative_feedback"]["active"] is False
    assert revoked["negative_feedback"]["revoked"] is True
    assert negative_feedback_active(
        current.model_copy(update={"metadata": revoked["metadata"]})
    ) is False

    # Expiry makes an otherwise active negative state inactive.
    expired = current.model_copy(
        update={
            "metadata": {
                "negative_feedback": {
                    **state,
                    "expires_at": "2000-01-01T00:00:00+00:00",
                }
            }
        }
    )
    assert negative_feedback_active(expired) is False

    # A single low-confidence rejection must not cross the gate.
    low = _item("mem_low", "低置信拒绝", confidence=0.5)
    for _ in range(NEGATIVE_FEEDBACK_THRESHOLD):
        effect = apply_feedback_effect(low, "rejected", {"confidence": 0.1})
        low = low.model_copy(update={"metadata": effect["metadata"]})
    assert low.metadata["negative_feedback"]["active"] is False


def test_decay_reason_rules() -> None:
    now = "2026-06-01T00:00:00+00:00"
    fresh = _item("mem_fresh", "新记忆", importance=0.6)
    fresh.updated_at = "2026-05-30T00:00:00+00:00"
    assert decay_reason(fresh, now=now, ttl_days=90) is None

    expired = _item("mem_ttl", "过期记忆", ttl_at="2026-05-01T00:00:00+00:00")
    assert decay_reason(expired, now=now, ttl_days=90) == "ttl_expired"

    stale = _item("mem_stale", "低重要旧记忆", importance=0.05)
    stale.updated_at = "2025-01-01T00:00:00+00:00"
    assert (
        decay_reason(stale, now=now, ttl_days=90, low_importance=0.25)
        == "low_importance_stale"
    )

    never_accessed = _item(
        "mem_never", "长期未访问", importance=0.8, access_count=0
    )
    never_accessed.updated_at = "2025-01-01T00:00:00+00:00"
    assert decay_reason(never_accessed, now=now, ttl_days=90) == "unaccessed_stale"


def test_temporal_match_helpers() -> None:
    item = _item("mem_time", "时间过滤", valid_time="2026-01-01T00:00:00+00:00")
    item.metadata = {"valid_until": "2026-12-31T00:00:00+00:00"}
    item.transaction_time = "2026-02-01T00:00:00+00:00"
    assert matches_valid_time(item, {"start": "2026-01-01T00:00:00+00:00", "end": "2026-02-01T00:00:00+00:00"})
    assert not matches_valid_time(item, {"start": "2025-01-01T00:00:00+00:00", "end": "2025-12-31T00:00:00+00:00"})
    assert matches_valid_time(item, "2026-06-01T00:00:00+00:00")
    assert not matches_valid_time(item, "2027-06-01T00:00:00+00:00")
    assert matches_transaction_time(item, {"start": "2026-01-15T00:00:00+00:00", "end": "2026-03-01T00:00:00+00:00"})
    assert not matches_transaction_time(item, {"start": "2026-03-02T00:00:00+00:00", "end": "2026-04-01T00:00:00+00:00"})


def test_graphiti_timeline_missing_dependency_degrades(tmp_path: Path, monkeypatch) -> None:
    import app.infrastructure.memory.timeline_adapter as timeline_module

    _db, store, _vector = _store(tmp_path)
    monkeypatch.setattr(timeline_module, "has_graphiti_dependency", lambda: False)
    adapter = GraphitiTimelineAdapter(
        store, endpoint="http://127.0.0.1:9", api_key="unit-key"
    )
    assert adapter.degraded is True
    assert adapter.degradation_reason == "missing_dependency:graphiti_core"

