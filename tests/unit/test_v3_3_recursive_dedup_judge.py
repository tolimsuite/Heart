from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.capabilities.media.dedup.semantic import check_semantic_segment
from app.capabilities.media.quality.failure_modes import (
    FAILURE_RETRY_ACTIONS,
    FailureModeLibrary,
    resolve_failure_library_path,
)
from app.core.config.settings import Settings
from app.domain.models.vector import VectorHit
from app.domain.ports import VectorStore
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.memory_store import MemoryStore
from app.infrastructure.quality.semantic_judge_adapters import (
    ApiSemanticJudge,
    EvalyticSemanticJudge,
    build_semantic_judge_runtime,
)


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_v33_settings_defaults_and_env_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    assert settings.recursive_decompose_enabled is True
    assert settings.incremental_decompose_enabled is True
    assert settings.semantic_dedup_enabled is True
    assert settings.semantic_judge_backend == "mock"
    assert settings.auto_retry_enabled is False
    assert settings.auto_retry_max_attempts == 2
    assert settings.failure_mode_library_path is None

    monkeypatch.setenv("MEMORY_GATEWAY_RECURSIVE_DECOMPOSE_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_INCREMENTAL_DECOMPOSE_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_SEMANTIC_JUDGE_BACKEND", "api")
    monkeypatch.setenv("MEMORY_GATEWAY_AUTO_RETRY_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS", "4")
    monkeypatch.setenv("MEMORY_GATEWAY_FAILURE_MODE_LIBRARY_PATH", "C:/tmp/lib.json")
    monkeypatch.setenv("SEMANTIC_JUDGE_API_KEY", "unit-judge-key")
    monkeypatch.setenv("SEMANTIC_JUDGE_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("SEMANTIC_JUDGE_MODEL", "unit-judge")
    from app.core.config.settings import get_settings

    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.recursive_decompose_enabled is False
        assert parsed.incremental_decompose_enabled is False
        assert parsed.semantic_dedup_enabled is False
        assert parsed.semantic_judge_backend == "api"
        assert parsed.auto_retry_enabled is True
        assert parsed.auto_retry_max_attempts == 4
        assert parsed.failure_mode_library_path == "C:/tmp/lib.json"
        assert parsed.semantic_judge_api_key == "unit-judge-key"
        assert parsed.semantic_judge_base_url == "http://127.0.0.1:9"
        assert parsed.semantic_judge_model == "unit-judge"
    finally:
        get_settings.cache_clear()


def test_failure_mode_library_covers_modes_and_actions(tmp_path: Path) -> None:
    path = resolve_failure_library_path(_settings(tmp_path))
    assert path.exists()
    library = FailureModeLibrary.load(path)
    assert library.source == "config"
    assert library.degraded is False
    required_modes = {
        "违和感",
        "错位",
        "音画不同步",
        "穿模",
        "闪烁",
        "字幕乱码",
        "文本幻觉/格式错误",
        "图像畸变/OCR乱码",
        "音频噪声/静音/时长不匹配",
        "跨模态不一致",
        "拆解产物低质",
    }
    assert required_modes.issubset(set(library.modes))
    seen_actions = {library.action_for(mode) for mode in required_modes}
    assert seen_actions <= set(FAILURE_RETRY_ACTIONS)
    assert {"rewrite_prompt", "reduce_motion", "change_seed", "split_scene"} <= seen_actions
    assert "human_review" in FAILURE_RETRY_ACTIONS
    assert library.action_for("违和感") == "rewrite_prompt"
    retry = library.resolve(["违和感"])
    assert retry["retryable"] is True
    assert retry["retry_action"] == "rewrite_prompt"
    assert library.resolve(["内容安全风险"])["retryable"] is False
    assert library.resolve(["内容安全风险"])["retry_action"] == "human_review"
    assert library.resolve(["违和感", "内容安全风险"])["retryable"] is False
    assert library.is_retryable(["配额耗尽"]) is False
    assert library.is_retryable([]) is False

    fallback = FailureModeLibrary.load(tmp_path / "missing.json")
    assert fallback.degraded is True
    assert fallback.source == "builtin"
    assert "failure_mode_library_fallback" in (fallback.degradation_reason or "")
    assert fallback.modes


class _FakeVectorStore(VectorStore):
    def __init__(self, hits: list[VectorHit]) -> None:
        self.hits = hits
        self.calls: list[tuple[str, int, dict | None]] = []

    def upsert(self, item_id, text, metadata=None):
        return None

    def search(self, query_text, top_k=10, filters=None):
        self.calls.append((query_text, top_k, filters))
        return list(self.hits)

    def filter_search(self, filters=None, top_k=100):
        return []

    def delete(self, item_id):
        return None

    def embed(self, text):
        return [0.0, 0.0, 0.0, 0.0]


def _insert_segment(db: Database, segment_id: str, tenant_id: str, video_id: str) -> None:
    db.execute(
        """
        INSERT INTO segment
          (id, tenant_id, video_id, task_id, parent_segment_id, segment_type,
           sequence, start_ms, end_ms, text, summary, entities_json, asr_text,
           ocr_text, embedding_json, quality_score, status, metadata_json, created_at)
        VALUES (?, ?, ?, 'task_x', NULL, 'shot', 1, 0, 3000, 'old summary',
                'old summary', '[]', '', '', '[]', 0.8, 'ready',
                '{"scene_index": 1, "shot_index": 1}', datetime('now'))
        """,
        (segment_id, tenant_id, video_id),
    )


def test_semantic_segment_dedup_duplicate_grey_zone_and_scope(tmp_path: Path) -> None:
    db = Database(tmp_path / "semantic.sqlite")
    db.init_schema()
    store = MemoryStore(db)
    _insert_segment(db, "seg_old", "tenant_demo", "video_old")
    hit = VectorHit(
        item_id="emb_old",
        score=0.86,
        metadata={
            "segment_id": "seg_old",
            "tenant_id": "tenant_demo",
            "project_id": "p1",
            "canvas_id": "c1",
            "memory_type": "artifact_memory",
            "video_id": "video_old",
        },
    )
    vector = _FakeVectorStore([hit])
    decision = check_semantic_segment(
        db,
        vector,
        store,
        text="new summary",
        tenant_id="tenant_demo",
        segment_id="seg_new",
        video_id="video_new",
        project_id="p1",
        canvas_id="c1",
        start_ms=3000,
        threshold_duplicate=0.92,
        threshold_suspect=0.78,
    )
    assert decision.decision == "suspected_duplicate"
    assert decision.level == "semantic_segment"
    assert decision.candidate_id == "seg_old"
    assert decision.human_review_required is True
    relation = store.get_dedup_relation(decision.relation_id)
    assert relation["dedup_level"] == "semantic_segment"
    assert relation["source_type"] == "segment"
    assert relation["candidate_type"] == "segment"
    assert relation["decision"] == "suspected_duplicate"
    assert relation["human_review_required"] == 1
    assert relation["time_offset_ms"] == 3000
    assert "seg_old" in (relation["target_segment_range"] or "")
    assert db.fetchone("SELECT * FROM segment WHERE id = 'seg_old'")["id"] == "seg_old"
    # Scope filters were passed to the vector store search.
    filters = vector.calls[0][2]
    assert filters == {
        "tenant_id": "tenant_demo",
        "project_id": "p1",
        "canvas_id": "c1",
        "memory_type": "artifact_memory",
    }

    duplicate = check_semantic_segment(
        db,
        _FakeVectorStore([VectorHit(item_id="e", score=0.97, metadata=dict(hit.metadata))]),
        store,
        text="new summary",
        tenant_id="tenant_demo",
        segment_id="seg_new2",
        video_id="video_new",
        project_id="p1",
        canvas_id="c1",
        start_ms=3000,
        threshold_duplicate=0.92,
        threshold_suspect=0.78,
    )
    assert duplicate.decision == "duplicate"
    dup_relation = store.get_dedup_relation(duplicate.relation_id)
    assert dup_relation["decision"] == "duplicate"
    assert dup_relation["human_review_required"] == 0

    unique = check_semantic_segment(
        db,
        _FakeVectorStore([VectorHit(item_id="e", score=0.4, metadata=dict(hit.metadata))]),
        store,
        text="different summary",
        tenant_id="tenant_demo",
        segment_id="seg_new3",
        video_id="video_new",
        project_id="p1",
        canvas_id="c1",
    )
    assert unique.decision == "unique"
    assert unique.relation_id is None

    cross_tenant = check_semantic_segment(
        db,
        _FakeVectorStore(
            [
                VectorHit(
                    item_id="e",
                    score=0.99,
                    metadata={**hit.metadata, "tenant_id": "tenant_other"},
                )
            ]
        ),
        store,
        text="new summary",
        tenant_id="tenant_demo",
        segment_id="seg_new4",
        project_id="p1",
        canvas_id="c1",
    )
    assert cross_tenant.decision == "unique"
    assert cross_tenant.relation_id is None


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeHttpClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Resp(self.payload)


def test_api_semantic_judge_success_and_verdict_parsing() -> None:
    verdict = {
        "score": 0.82,
        "aspects": {"instruction_following": 0.8},
        "failure_modes": [],
    }
    client = _FakeHttpClient(
        {"choices": [{"message": {"content": json.dumps(verdict)}}]}
    )
    judge = ApiSemanticJudge(
        "text", base_url="http://127.0.0.1:9/v1", api_key="unit-key", client=client
    )
    result = judge.judge("prompt", "content")
    assert result["score"] == 0.82
    assert result["details"]["backend"] == "api"
    assert "unit-key" not in str(result)
    url, kwargs = client.calls[0]
    assert url.endswith("/chat/completions")
    assert kwargs["headers"]["Authorization"] == "Bearer unit-key"

    failing = _FakeHttpClient({})
    failing.post = lambda *a, **k: _Resp({"error": "x"})  # type: ignore[assignment]
    direct_judge = ApiSemanticJudge(
        "text", base_url=None, api_key=None, client=SimpleNamespace(
            post=lambda *a, **k: _Resp({"score": 0.6, "failure_modes": ["违和感"]})
        )
    )
    assert direct_judge.judge("p", "c")["score"] == 0.6


def test_evalytic_semantic_judge_lazy_adapter(monkeypatch) -> None:
    fake = SimpleNamespace(
        judge=lambda prompt, content, **kwargs: {
            "score": 0.77,
            "aspects": {"topic_relevance": 0.7},
            "failure_modes": [],
        }
    )
    monkeypatch.setitem(sys.modules, "fake_evalytic_mod", fake)
    judge = EvalyticSemanticJudge("text", module_name="fake_evalytic_mod")
    verdict = judge.judge("p", "c")
    assert verdict["score"] == 0.77
    assert verdict["details"]["backend"] == "evalytic"

    missing = EvalyticSemanticJudge("vlm", module_name="does_not_exist_evalytic")
    with pytest.raises(Exception) as exc:
        missing.judge("p", "c")
    assert exc.value


def test_semantic_judge_runtime_fallback_and_degraded(tmp_path: Path, monkeypatch) -> None:
    import app.infrastructure.quality.semantic_judge_adapters as adapters

    fallback_text = SimpleNamespace(judge=lambda p, c: {"score": 0.5})
    fallback_vlm = SimpleNamespace(judge=lambda p, c: {"score": 0.5})
    fallback_cross = SimpleNamespace(judge=lambda p, c: {"score": 0.5})

    mock_settings = _settings(tmp_path, semantic_judge_backend="mock")
    runtime = build_semantic_judge_runtime(
        mock_settings,
        fallback_text=fallback_text,
        fallback_vlm=fallback_vlm,
        fallback_cross=fallback_cross,
    )
    assert runtime.backend == "mock"
    assert runtime.degraded is False
    assert runtime.text_judge is fallback_text

    api_settings = _settings(
        tmp_path,
        semantic_judge_backend="api",
        semantic_judge_base_url=None,
        semantic_judge_api_key=None,
    )
    runtime_api = build_semantic_judge_runtime(
        api_settings,
        fallback_text=fallback_text,
        fallback_vlm=fallback_vlm,
        fallback_cross=fallback_cross,
    )
    assert runtime_api.degraded is True
    assert runtime_api.degradation_reason == "missing_credentials:semantic_judge"
    assert runtime_api.backend == "mock"
    assert runtime_api.text_judge is fallback_text
    assert "text" in runtime_api.degraded_judges

    configured_api = _settings(
        tmp_path,
        semantic_judge_backend="api",
        semantic_judge_base_url="http://127.0.0.1:9",
        semantic_judge_api_key="unit-key",
        semantic_judge_model="unit-model",
    )
    runtime_configured = build_semantic_judge_runtime(
        configured_api,
        fallback_text=fallback_text,
        fallback_vlm=fallback_vlm,
        fallback_cross=fallback_cross,
    )
    assert runtime_configured.backend == "api"
    assert runtime_configured.degraded is False
    assert isinstance(runtime_configured.text_judge, ApiSemanticJudge)

    monkeypatch.setattr(adapters, "has_evalytic_dependency", lambda: None)
    evalytic_settings = _settings(tmp_path, semantic_judge_backend="evalytic")
    runtime_evalytic = build_semantic_judge_runtime(
        evalytic_settings,
        fallback_text=fallback_text,
        fallback_vlm=fallback_vlm,
        fallback_cross=fallback_cross,
    )
    assert runtime_evalytic.degraded is True
    assert runtime_evalytic.degradation_reason == "missing_dependency:evalytic"
    assert runtime_evalytic.text_judge is fallback_text

    unknown = build_semantic_judge_runtime(
        _settings(tmp_path, semantic_judge_backend="unknown"),
        fallback_text=fallback_text,
        fallback_vlm=fallback_vlm,
        fallback_cross=fallback_cross,
    )
    assert unknown.degraded is True
    assert "unsupported_semantic_judge_backend" in (unknown.degradation_reason or "")


def test_plan_children_supports_shot_and_segment_scopes() -> None:
    from app.capabilities.media.video.recursive import plan_children

    parent = {
        "id": "task_parent",
        "tenant_id": "tenant_demo",
        "user_id": "user_demo",
        "depth": 0,
        "task_type": "video_decompose",
        "video_id": "video_1",
    }
    plan = {
        "should_recurse": True,
        "child_scopes": [
            {
                "scope_type": "shot",
                "scene_index": 1,
                "shot_index": 2,
                "summary": "shot summary",
                "start_ms": 1000,
                "end_ms": 2000,
            },
            {
                "scope_type": "segment",
                "scene_index": 1,
                "shot_index": 1,
                "segment_id": "seg_abc",
                "summary": "segment summary",
            },
        ],
    }
    definitions = plan_children(parent, plan, "v3")
    assert len(definitions) == 2
    shot, segment = definitions
    assert shot["scope"]["scope_type"] == "shot"
    assert shot["scope"]["shot_index"] == 2
    assert shot["idempotency_key"] == "task_parent:shot:1:2"
    assert segment["scope"]["scope_type"] == "segment"
    assert segment["scope"]["segment_id"] == "seg_abc"
    assert segment["idempotency_key"] == "task_parent:segment:seg_abc"
    assert parent["depth"] == 0
