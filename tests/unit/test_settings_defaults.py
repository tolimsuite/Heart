from __future__ import annotations

from pathlib import Path

from app.core.config.settings import Settings


def test_media_node_backends_default_to_mock(tmp_path: Path) -> None:
    settings = Settings(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=tmp_path / "configs",
    )
    assert settings.profile == "local"
    assert settings.provider == "mock"
    assert settings.media_backend == "mock"
    assert settings.preprocess_backend == "mock"
    assert settings.scene_backend == "mock"
    assert settings.keyframe_backend == "mock"
    assert settings.ocr_backend == "mock"
    assert settings.asr_backend == "mock"
    assert settings.caption_backend == "mock"
    assert settings.summary_backend == "mock"
    assert settings.embedding_backend == "mock"
    assert settings.video_fingerprinter == "mock"
