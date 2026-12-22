from __future__ import annotations

from pathlib import Path

from app.capabilities.media.video.nodes import PreprocessOutput, SceneDetectNode
from app.core.config.settings import Settings
from app.core.media_factory import build_media_nodes
from app.infrastructure.media.adapters import PyAvSceneScanner
from app.infrastructure.persistence.database import Database
from app.infrastructure.storage.object_store import LocalObjectStore
from app.infrastructure.vector.store import SqliteVectorStore


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "scene.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        scene_backend="pyav",
        scene_cut_threshold=0.25,
    )
    values.update(overrides)
    return Settings(**values)


def _write_video(path: Path, values: list[int]) -> None:
    import av
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        for value in values:
            array = np.full((48, 64, 3), value, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(array, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def test_pyav_scene_scanner_detects_real_hard_cut(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _write_video(settings.object_dir / "videos" / "cut.mp4", [30, 30, 30, 30, 30, 30, 220, 220, 220, 220, 220, 220])
    scanner = PyAvSceneScanner(SceneDetectNode(), settings)
    result = scanner.execute(
        PreprocessOutput(video_id="video_cut", uri="local://videos/cut.mp4", duration_ms=1200)
    )
    assert result.degraded is False, result.degradation_reason
    assert result.backend == "pyav"
    assert result.scene_count == 2
    assert len(result.scenes) == 2
    assert result.scenes[0].start_ms == 0
    assert 1000 <= result.scenes[0].end_ms <= 1400
    assert result.scenes[1].start_ms == result.scenes[0].end_ms
    assert result.scenes[1].end_ms == result.duration_ms
    assert result.duration_ms >= 2000
    assert all(len(scene.shots) == 2 for scene in result.scenes)


def test_pyav_scene_scanner_handles_single_scene_and_missing_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _write_video(settings.object_dir / "same.mp4", [128] * 8)
    scanner = PyAvSceneScanner(SceneDetectNode(), settings)
    single = scanner.execute(PreprocessOutput(video_id="same", uri="local://same.mp4", duration_ms=1600))
    assert single.degraded is False and single.scene_count == 1
    assert single.scenes[0].end_ms == single.duration_ms

    missing = scanner.execute(
        PreprocessOutput(video_id="missing", uri="local://missing.mp4", duration_ms=1000)
    )
    assert missing.degraded is True and missing.backend == "mock"
    assert missing.requested_backend == "pyav"
    assert missing.degradation_reason == "local_media_file_not_found"

    db = Database(settings.db_path)
    db.init_schema()
    nodes = build_media_nodes(
        LocalObjectStore(settings.object_dir), SqliteVectorStore(db), settings
    )
    assert isinstance(nodes["scene_detect"], PyAvSceneScanner)
