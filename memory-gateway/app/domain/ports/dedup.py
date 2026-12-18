from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.domain.models.dedup import (
    SegmentMatch,
    TextDedupResult,
    VideoFingerprint,
)


class TextDeduper(ABC):
    """Boundary aligned to common text deduplication concepts (MinHash/SimHash/Bloom); local default is self-developed."""

    @abstractmethod
    def compare(self, left: str, right: str) -> TextDedupResult:
        raise NotImplementedError


class VideoFingerprinter(ABC):
    """Boundary aligned to proven-audit (PyAV decode + PDQ + time offset)."""

    @abstractmethod
    def fingerprint(
        self, video_uri: str, metadata: dict[str, Any] | None = None
    ) -> VideoFingerprint:
        raise NotImplementedError

    @abstractmethod
    def compare(self, left: VideoFingerprint, right: VideoFingerprint) -> float:
        raise NotImplementedError

    @abstractmethod
    def detect_segment_matches(
        self, query: VideoFingerprint, candidate: VideoFingerprint
    ) -> list[SegmentMatch]:
        raise NotImplementedError


class SegmentTransferDetector(ABC):
    """proven-audit style hook for cross-video segment reuse detection."""

    @abstractmethod
    def detect(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise NotImplementedError
