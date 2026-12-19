from __future__ import annotations

from dataclasses import dataclass

from app.core.config.settings import Settings


SUPPORTED_MOCK_BACKENDS = {
    "preprocess": "mock",
    "scene_detect": "mock",
    "keyframe": "mock",
    "ocr": "mock",
    "asr": "mock",
    "visual_caption": "mock",
    "summarize_entity": "mock",
    "embedding": "mock",
}


@dataclass(frozen=True)
class MediaBackendConfig:
    """Requested media backends and the effective local fallback selection.

    V2-2 ships optional adapters with lazy dependencies. The config keeps the
    requested names for diagnostics; individual adapters may still degrade to
    Mock and report the reason on their node output.
    """

    requested: dict[str, str]
    effective: dict[str, str]
    degraded: dict[str, str]

    @classmethod
    def from_settings(cls, settings: Settings) -> "MediaBackendConfig":
        requested = {
            "preprocess": settings.preprocess_backend,
            "scene_detect": settings.scene_backend,
            "keyframe": settings.keyframe_backend,
            "ocr": settings.ocr_backend,
            "asr": settings.asr_backend,
            "visual_caption": settings.caption_backend,
            "summarize_entity": settings.summary_backend,
            "embedding": settings.embedding_backend,
            "video_fingerprinter": settings.video_fingerprinter,
        }
        effective = {
            node: SUPPORTED_MOCK_BACKENDS.get(node, "mock")
            for node in requested
        }
        degraded = {
            node: "requested_backend_may_degrade_to_mock"
            for node, backend in requested.items()
            if backend.casefold() != "mock"
        }
        return cls(requested=requested, effective=effective, degraded=degraded)
