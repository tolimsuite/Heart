from __future__ import annotations

from io import BytesIO
from pathlib import Path

from app.capabilities.media.video.nodes import KeyframeInput, KeyframeNode, Shot
from app.core.config.settings import Settings
from app.infrastructure.media.adapters import HeuristicKeyframeExtractor
from app.infrastructure.storage.object_store import LocalObjectStore


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "keyframes.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def _write_video(path: Path) -> None:
    import av
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        for value in (20, 70, 130, 190, 240):
            array = np.full((48, 64, 3), value, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(array, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def test_heuristic_keyframe_extractor_writes_real_jpeg(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = LocalObjectStore(settings.object_dir)
    _write_video(settings.object_dir / "videos" / "sample.mp4")
    extractor = HeuristicKeyframeExtractor(KeyframeNode(store), settings)
    result = extractor.execute(
        KeyframeInput(
            task_id="task_real_keyframe",
            video_id="video_real",
            video_uri="local://videos/sample.mp4",
            run_id="run_real",
            scene_index=1,
            shot=Shot(index=1, start_ms=0, end_ms=1000, description="sample shot"),
        )
    )
    assert result.degraded is False, result.degradation_reason
    assert result.backend == "heuristic"
    assert result.requested_backend == "heuristic"
    assert len(result.artifacts) == 1
    artifact = result.artifacts[0]
    assert artifact.uri.startswith("local://videos/video_real/runs/run_real/keyframes/")
    assert artifact.uri.endswith(".jpg")
    assert artifact.content_type == "image/jpeg"
    assert artifact.metadata["kind"] == "extracted_frame"
    assert artifact.metadata["decoder"] == "pyav"
    assert artifact.metadata["timestamp_ms"] in {400, 600}
    data = store.read_bytes(artifact.uri)
    assert data.startswith(b"\xff\xd8")
    assert len(data) == artifact.size_bytes
    from PIL import Image

    with Image.open(BytesIO(data)) as image:
        assert image.format == "JPEG"
        assert image.size == (64, 48)


def test_heuristic_keyframe_explicitly_degrades_when_video_missing(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = LocalObjectStore(settings.object_dir)
    extractor = HeuristicKeyframeExtractor(KeyframeNode(store), settings)
    result = extractor.execute(
        KeyframeInput(
            task_id="task_missing",
            video_id="video_missing",
            video_uri=str(tmp_path / "no-such-video.mp4"),
            scene_index=1,
            shot=Shot(index=1, start_ms=0, end_ms=1000),
        )
    )
    assert result.degraded is True
    assert result.backend == "mock"
    assert result.requested_backend == "heuristic"
    assert result.degradation_reason == "local_media_file_not_found"
    assert result.artifacts[0].content_type == "application/json"
