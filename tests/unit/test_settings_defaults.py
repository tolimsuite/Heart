from __future__ import annotations

from pathlib import Path

from app.core.config.settings import Settings, get_settings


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
    assert settings.generation_polling_reconcile_interval_seconds == 30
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


def test_generation_polling_reconcile_interval_env_override_and_bounds(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        "MEMORY_GATEWAY_GENERATION_POLLING_RECONCILE_INTERVAL_SECONDS",
        raising=False,
    )
    get_settings.cache_clear()
    try:
        assert get_settings().generation_polling_reconcile_interval_seconds == 30

        monkeypatch.setenv(
            "MEMORY_GATEWAY_GENERATION_POLLING_RECONCILE_INTERVAL_SECONDS", "45"
        )
        get_settings.cache_clear()
        assert get_settings().generation_polling_reconcile_interval_seconds == 45

        for raw in ("0", "-5"):
            monkeypatch.setenv(
                "MEMORY_GATEWAY_GENERATION_POLLING_RECONCILE_INTERVAL_SECONDS", raw
            )
            get_settings.cache_clear()
            assert get_settings().generation_polling_reconcile_interval_seconds == 1

        monkeypatch.setenv(
            "MEMORY_GATEWAY_GENERATION_POLLING_RECONCILE_INTERVAL_SECONDS", "not-a-number"
        )
        get_settings.cache_clear()
        assert get_settings().generation_polling_reconcile_interval_seconds == 30
    finally:
        get_settings.cache_clear()
