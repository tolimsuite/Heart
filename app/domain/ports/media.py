from __future__ import annotations

from typing import Any, Protocol


class MediaNodePort(Protocol):
    """Common protocol for replaceable video-pipeline node adapters."""

    name: str = ""

    def run(self, payload: Any) -> Any: ...


class PreprocessPort(MediaNodePort, Protocol):
    pass


class SceneDetectPort(MediaNodePort, Protocol):
    pass


class KeyframePort(MediaNodePort, Protocol):
    pass


class OCRPort(MediaNodePort, Protocol):
    pass


class ASRPort(MediaNodePort, Protocol):
    pass


class VisualCaptionPort(MediaNodePort, Protocol):
    pass


class SummaryEntityPort(MediaNodePort, Protocol):
    pass


class EmbeddingPort(MediaNodePort, Protocol):
    pass
