from __future__ import annotations

from pathlib import Path

from app.capabilities.media.video.nodes import PreprocessInput, PreprocessNode, VideoRef
from app.core.config.settings import Settings
from app.infrastructure.storage.object_store import LocalObjectStore
from app.infrastructure.vector.store import SqliteVectorStore
from app.infrastructure.persistence.database import Database
from app.core.media_factory import build_media_nodes


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        base_dir=PROJECT_ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        **overrides,
    )


def test_default_media_factory_keeps_mock_nodes(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    nodes = build_media_nodes(
        LocalObjectStore(settings.object_dir),
        SqliteVectorStore(db),
        settings,
    )
    assert isinstance(nodes["preprocess"], PreprocessNode)
    assert nodes["preprocess"].name == "preprocess"


def test_requested_real_backend_degrades_to_mock_visibly(tmp_path):
    settings = _settings(
        tmp_path,
        preprocess_backend="pyav",
        scene_backend="pyscenedetect",
        ocr_backend="paddleocr",
        asr_backend="faster_whisper",
        caption_backend="qwen_vl",
        summary_backend="llm",
        embedding_backend="clip",
        keyframe_backend="heuristic",
    )
    db = Database(settings.db_path)
    db.init_schema()
    nodes = build_media_nodes(
        LocalObjectStore(settings.object_dir),
        SqliteVectorStore(db),
        settings,
    )
    result = nodes["preprocess"].execute(
        PreprocessInput(
            video=VideoRef(uri="mock://v2-2/video.mp4", metadata={"duration_ms": 12000})
        )
    )
    assert result.backend == "mock"
    assert result.requested_backend == "pyav"
    assert result.degraded is True
    assert result.degradation_reason

    keyframe = nodes["keyframe"]
    assert getattr(keyframe, "requested_backend", None) == "heuristic"
