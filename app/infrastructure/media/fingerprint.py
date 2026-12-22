from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from app.core.config.settings import Settings
from app.domain.models.dedup import (
    FrameFingerprint,
    SegmentFingerprint,
    SegmentMatch,
    VideoFingerprint,
)
from app.domain.ports.dedup import VideoFingerprinter
from app.infrastructure.dedup.adapters import MockVideoFingerprinter


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class ProvenaAuditFingerprinter(VideoFingerprinter):
    """Optional PyAV + PDQ + segment-time-offset adapter.

    If PyAV, PDQ or a local sample is unavailable, the deterministic Mock
    fingerprinter is used and the returned fingerprint is explicitly degraded.
    """

    requested_backend = "provena_audit"

    def __init__(
        self,
        settings: Settings | None = None,
        fallback: VideoFingerprinter | None = None,
        *,
        object_store: Any | None = None,
    ) -> None:
        self.settings = settings
        self.fallback = fallback or MockVideoFingerprinter()
        self.object_store = object_store
        self.last_degraded = False
        self.last_degradation_reason: str | None = None

    def _degraded(self, video_uri: str, metadata: dict[str, Any], reason: str) -> VideoFingerprint:
        result = self.fallback.fingerprint(video_uri, metadata)
        self.last_degraded = True
        self.last_degradation_reason = reason
        return result.model_copy(
            update={
                "backend": "mock",
                "requested_backend": self.requested_backend,
                "degraded": True,
                "degradation_reason": reason,
                "placeholder": True,
            }
        )

    @staticmethod
    def _pdq_value(image: Any) -> str:
        import numpy as np
        import pdqhash

        try:
            array = np.asarray(image)
            if array.ndim == 2:
                array = np.stack([array, array, array], axis=-1)
            array = np.ascontiguousarray(array)
        except Exception:
            array = image
        for name in ("compute_pdq", "pdq_hash", "compute"):
            function = getattr(pdqhash, name, None)
            if not callable(function):
                continue
            try:
                value = function(array)
            except TypeError:
                value = function(image)
            if isinstance(value, tuple):
                value = value[0]
            if isinstance(value, (bytes, bytearray)):
                return bytes(value).hex()
            if isinstance(value, np.ndarray):
                bits = [int(bit) & 1 for bit in value.ravel().tolist()]
                hex_value = "".join(str(bit) for bit in bits)
                if len(hex_value) % 4 == 0:
                    return f"{int(hex_value, 2):0{len(hex_value) // 4}x}"
                return hex_value
            return str(value)
        raise RuntimeError("pdqhash_compute_function_not_found")

    def _materialize_video(self, video_uri: str) -> tuple[Path | None, Path | None, str | None]:
        raw = str(video_uri or "").strip()
        parsed = urlsplit(raw)
        scheme = parsed.scheme.casefold() if "://" in raw or raw.startswith("local:") else ""
        if raw.startswith("local://") and self.object_store is None and self.settings is not None:
            root = Path(self.settings.object_dir).resolve()
            target = (root / unquote(raw[len("local://") :]).lstrip("/")).resolve()
            if target == root or root not in target.parents:
                return None, None, "local_media_path_outside_object_store"
            if not target.is_file():
                return None, None, "local_media_file_not_found"
            return target, None, None
        if scheme in {"local", "s3", "minio"}:
            if self.object_store is None:
                return None, None, "object_store_not_configured"
            try:
                data = self.object_store.read_bytes(raw)
            except Exception as exc:
                return None, None, f"object_storage_read_failed:{type(exc).__name__}"
            suffix = Path(parsed.path).suffix.casefold() or ".mp4"
            if suffix not in {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}:
                suffix = ".mp4"
            handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
            try:
                handle.write(data)
            finally:
                handle.close()
            temp_path = Path(handle.name)
            return temp_path, temp_path, None
        if scheme in {"http", "https"}:
            return None, None, "remote_media_fetch_not_configured"
        path = Path(raw) if raw else None
        if path is None or not path.is_file():
            return None, None, "local_media_file_not_found"
        return path, None, None

    def fingerprint(
        self, video_uri: str, metadata: dict[str, Any] | None = None
    ) -> VideoFingerprint:
        metadata = metadata or {}
        if (
            self.settings is not None
            and self.settings.task_engine.casefold().strip() not in {"queue", "durable"}
        ):
            return self._degraded(
                video_uri, metadata, "requires_queue_task_engine"
            )
        path, temporary_path, unavailable_reason = self._materialize_video(video_uri)
        if path is None:
            return self._degraded(
                video_uri, metadata, unavailable_reason or "local_media_file_not_found"
            )
        if not _has_module("av"):
            return self._degraded(video_uri, metadata, "missing_dependency:av")
        if not _has_module("pdqhash"):
            return self._degraded(video_uri, metadata, "missing_dependency:pdqhash")
        try:
            import av
            from PIL import ImageStat

            frames: list[FrameFingerprint] = []
            low_variance = 0
            with av.open(str(path)) as container:
                stream = next(
                    (item for item in container.streams if item.type == "video"),
                    None,
                )
                if stream is None:
                    raise RuntimeError("no_video_stream")
                fps = float(stream.average_rate or 24.0)
                duration = (
                    float(container.duration) / float(av.time_base)
                    if container.duration
                    else 1.0
                )
                sample_every = max(1, int(fps))
                for index, frame in enumerate(container.decode(stream)):
                    if index % sample_every:
                        continue
                    image = frame.to_image()
                    variance = float(sum(ImageStat.Stat(image).var) / 3.0)
                    if variance < 2.0:
                        low_variance += 1
                        continue
                    frames.append(
                        FrameFingerprint(
                            frame_index=index,
                            timestamp_ms=round(
                                float(frame.time or 0) * 1000
                            ),
                            pdq_hash=self._pdq_value(image),
                            low_variance=False,
                        )
                    )
                    if len(frames) >= 12:
                        break
            if not frames:
                raise RuntimeError("no_usable_frames")
            duration_ms = max(1, round(duration * 1000))
            midpoint = duration_ms // 2
            segments = [
                SegmentFingerprint(
                    segment_id="scene-01",
                    start_ms=0,
                    end_ms=midpoint,
                    frame_hashes=[
                        frame.pdq_hash
                        for frame in frames
                        if frame.timestamp_ms <= midpoint
                    ],
                    placeholder=False,
                ),
                SegmentFingerprint(
                    segment_id="scene-02",
                    start_ms=midpoint,
                    end_ms=duration_ms,
                    frame_hashes=[
                        frame.pdq_hash
                        for frame in frames
                        if frame.timestamp_ms > midpoint
                    ],
                    placeholder=False,
                ),
            ]
            self.last_degraded = False
            self.last_degradation_reason = None
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            return VideoFingerprint(
                phash=frames[0].pdq_hash,
                pdq_hash=frames[0].pdq_hash,
                frame_count=len(frames),
                low_variance_frames=low_variance,
                duration_ms=duration_ms,
                frames=frames,
                segments=segments,
                placeholder=False,
                backend=self.requested_backend,
                requested_backend=self.requested_backend,
                degraded=False,
            )
        except Exception as exc:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            return self._degraded(
                video_uri, metadata, f"{type(exc).__name__}:{exc}"
            )

    def compare(self, left: VideoFingerprint, right: VideoFingerprint) -> float:
        left_hash = str(left.pdq_hash or left.phash or "").strip().lower()
        right_hash = str(right.pdq_hash or right.phash or "").strip().lower()
        try:
            width = max(len(left_hash), len(right_hash)) * 4
            if not left_hash or not right_hash or width == 0:
                return 0.0
            distance = (int(left_hash, 16) ^ int(right_hash, 16)).bit_count()
            return round(max(0.0, 1.0 - distance / width), 6)
        except (TypeError, ValueError):
            return self.fallback.compare(left, right)

    def detect_segment_matches(
        self, query: VideoFingerprint, candidate: VideoFingerprint
    ) -> list[SegmentMatch]:
        matches = self.fallback.detect_segment_matches(query, candidate)
        for match in matches:
            match.placeholder = query.placeholder or candidate.placeholder
        return matches


def build_video_fingerprinter(
    settings: Settings,
    *,
    object_store: Any | None = None,
) -> VideoFingerprinter:
    if settings.video_fingerprinter.casefold() == "provena_audit":
        return ProvenaAuditFingerprinter(settings, object_store=object_store)
    return MockVideoFingerprinter()


__all__ = ["ProvenaAuditFingerprinter", "build_video_fingerprinter"]
