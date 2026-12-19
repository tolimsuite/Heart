from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from typing import Any

from app.domain.models.dedup import (
    FrameFingerprint,
    SegmentFingerprint,
    SegmentMatch,
    TextDedupResult,
    VideoFingerprint,
)
from app.domain.ports.dedup import (
    SegmentTransferDetector,
    TextDeduper,
    VideoFingerprinter,
)
from app.domain.text import tokenize


def _simhash64(text: str) -> int:
    tokens = tokenize(text)
    if not tokens:
        return 0
    vector = [0] * 64
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        value = int.from_bytes(digest[:8], "big")
        for bit in range(64):
            vector[bit] += 1 if value & (1 << bit) else -1
    result = 0
    for bit, weight in enumerate(vector):
        if weight >= 0:
            result |= 1 << bit
    return result


def _hamming_similarity(left: int, right: int) -> float:
    distance = (left ^ right).bit_count()
    return max(0.0, 1.0 - distance / 64.0)


class FallbackTextDeduper(TextDeduper):
    """SHA256 exact + Jaccard + 64-bit SimHash fallback.

    This intentionally avoids MinHash/LSH. The interface can be replaced by
    an optional external text deduplication package without changing callers.
    """

    def compare(self, left: str, right: str) -> TextDedupResult:
        left_text = re.sub(r"\s+", " ", (left or "").strip().casefold())
        right_text = re.sub(r"\s+", " ", (right or "").strip().casefold())
        if not left_text or not right_text:
            return TextDedupResult(
                similarity=0.0, method="empty", decision="unique"
            )
        left_hash = hashlib.sha256(left_text.encode("utf-8")).hexdigest()
        right_hash = hashlib.sha256(right_text.encode("utf-8")).hexdigest()
        if left_hash == right_hash:
            return TextDedupResult(
                similarity=1.0, method="sha256", decision="duplicate", exact=True
            )
        left_tokens = set(tokenize(left_text))
        right_tokens = set(tokenize(right_text))
        jaccard = (
            len(left_tokens & right_tokens) / len(left_tokens | right_tokens)
            if left_tokens and right_tokens
            else 0.0
        )
        sequence = SequenceMatcher(
            None, left_text.casefold(), right_text.casefold(), autojunk=False
        ).ratio()
        simhash = _hamming_similarity(_simhash64(left_text), _simhash64(right_text))
        similarity = round(max(jaccard, sequence, simhash), 6)
        if similarity >= 0.92:
            decision = "duplicate"
        elif similarity >= 0.72:
            decision = "suspected_duplicate"
        else:
            decision = "unique"
        method = max(
            (("jaccard", jaccard), ("sequence", sequence), ("simhash", simhash)),
            key=lambda item: item[1],
        )[0]
        return TextDedupResult(
            similarity=similarity, method=method, decision=decision
        )


class MockVideoFingerprinter(VideoFingerprinter):
    """Deterministic V1 placeholder; no PyAV/PDQ algorithm is implemented here."""

    def fingerprint(
        self, video_uri: str, metadata: dict[str, Any] | None = None
    ) -> VideoFingerprint:
        metadata = metadata or {}
        digest = hashlib.sha256((video_uri or "mock://video").encode("utf-8")).hexdigest()
        duration_ms = int(metadata.get("duration_ms") or 12000)
        frame_count = int(metadata.get("frame_count") or metadata.get("frames") or 24)
        low_variance_frames = int(metadata.get("low_variance_frames") or 0)
        frames = [
            FrameFingerprint(
                frame_index=index,
                timestamp_ms=round(index * duration_ms / max(1, frame_count - 1)),
                pdq_hash=hashlib.sha256(
                    f"{video_uri}:{index}".encode("utf-8")
                ).hexdigest()[:16],
                low_variance=index < low_variance_frames,
            )
            for index in range(min(8, max(1, frame_count)))
        ]
        return VideoFingerprint(
            phash=digest[:16],
            pdq_hash=digest[:16],
            frame_count=frame_count,
            low_variance_frames=low_variance_frames,
            duration_ms=duration_ms,
            frames=frames,
            segments=[
                SegmentFingerprint(
                    segment_id="scene-01",
                    start_ms=0,
                    end_ms=duration_ms // 2,
                    frame_hashes=[frame.pdq_hash for frame in frames[:4]],
                ),
                SegmentFingerprint(
                    segment_id="scene-02",
                    start_ms=duration_ms // 2,
                    end_ms=duration_ms,
                    frame_hashes=[frame.pdq_hash for frame in frames[4:]],
                ),
            ],
        )

    def compare(self, left: VideoFingerprint, right: VideoFingerprint) -> float:
        distance = sum(
            a != b for a, b in zip(left.phash, right.phash)
        )
        return round(1.0 - distance / max(1, min(len(left.phash), len(right.phash))), 6)

    def detect_segment_matches(
        self, query: VideoFingerprint, candidate: VideoFingerprint
    ) -> list[SegmentMatch]:
        """Placeholder segment match; real adapter will compare PDQ frame hashes."""

        if not query.segments or not candidate.segments:
            return []
        base_similarity = self.compare(query, candidate)
        matches: list[SegmentMatch] = []
        for query_segment in query.segments:
            best: SegmentMatch | None = None
            for candidate_segment in candidate.segments:
                query_hashes = set(query_segment.frame_hashes)
                candidate_hashes = set(candidate_segment.frame_hashes)
                overlap = (
                    len(query_hashes & candidate_hashes)
                    / max(1, len(query_hashes | candidate_hashes))
                )
                similarity = round(
                    max(0.0, min(1.0, 0.35 * base_similarity + 0.65 * overlap)), 6
                )
                if similarity < 0.72:
                    continue
                match = SegmentMatch(
                    query_video_id=str(query.phash),
                    candidate_video_id=str(candidate.phash),
                    query_segment_id=query_segment.segment_id,
                    candidate_segment_id=candidate_segment.segment_id,
                    offset_ms=candidate_segment.start_ms - query_segment.start_ms,
                    similarity=similarity,
                )
                if best is None or match.similarity > best.similarity:
                    best = match
            if best:
                matches.append(best)
        return matches


class ProvenaAuditFingerprinter(MockVideoFingerprinter):
    """Named interface alias for the future proven-audit worker adapter."""


class HeuristicSegmentTransferDetector(SegmentTransferDetector):
    """V1 placeholder: flags identical text hashes across different videos."""

    def detect(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        findings: list[dict[str, Any]] = []
        for segment in segments:
            text = str(segment.get("text") or segment.get("summary") or "").strip()
            if not text:
                continue
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            previous = seen.get(digest)
            if previous and previous.get("video_id") != segment.get("video_id"):
                findings.append(
                    {
                        "kind": "cross_video_segment_reuse",
                        "left_segment_id": previous.get("id"),
                        "right_segment_id": segment.get("id"),
                        "left_video_id": previous.get("video_id"),
                        "right_video_id": segment.get("video_id"),
                        "similarity": 1.0,
                        "placeholder": True,
                    }
                )
            seen[digest] = segment
        return findings
