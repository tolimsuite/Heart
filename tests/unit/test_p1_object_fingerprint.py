from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config.settings import Settings
from app.infrastructure.media.fingerprint import ProvenaAuditFingerprinter
from app.infrastructure.storage.object_store import LocalObjectStore


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "fingerprint.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        task_engine="queue",
        video_fingerprinter="provena_audit",
    )
    values.update(overrides)
    return Settings(**values)


def _video_bytes(tmp_path: Path) -> bytes:
    import av
    import numpy as np

    tmp = tmp_path / "synthetic-source.mp4"
    try:
        with av.open(str(tmp), "w") as container:
            stream = container.add_stream("mpeg4", rate=10)
            stream.width = 64
            stream.height = 64
            stream.pix_fmt = "yuv420p"
            for index in range(20):
                base = (np.indices((64, 64)).sum(axis=0) + index * 7).astype("uint8")
                frame = av.VideoFrame.from_ndarray(
                    np.stack([base, base, base], axis=-1), format="rgb24"
                )
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        return tmp.read_bytes()
    finally:
        tmp.unlink(missing_ok=True)


def test_real_video_fingerprint_reads_managed_object_store_uri(tmp_path: Path) -> None:
    pytest.importorskip("pdqhash")
    pytest.importorskip("PIL")
    settings = _settings(tmp_path)
    store = LocalObjectStore(settings.object_dir)
    uri = store.put_bytes("videos/object-sample.mp4", _video_bytes(tmp_path), "video/mp4")
    fingerprinter = ProvenaAuditFingerprinter(settings, object_store=store)
    fingerprint = fingerprinter.fingerprint(uri, {})
    assert fingerprint.degraded is False, fingerprint.degradation_reason
    assert fingerprint.placeholder is False
    assert fingerprint.backend == "provena_audit"
    assert fingerprint.requested_backend == "provena_audit"
    assert len(fingerprint.frames) >= 1
    assert all(len(frame.pdq_hash) == 64 for frame in fingerprint.frames)
    assert all(not segment.placeholder for segment in fingerprint.segments)

    missing = fingerprinter.fingerprint("local://videos/missing.mp4", {})
    assert missing.degraded is True and missing.placeholder is True
    assert str(missing.degradation_reason).startswith("object_storage_read_failed:")
    remote = fingerprinter.fingerprint("https://cdn.example.test/video.mp4", {})
    assert remote.degraded is True
    assert remote.degradation_reason == "remote_media_fetch_not_configured"
