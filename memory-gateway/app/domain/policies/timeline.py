"""V3 temporal-memory helpers: validity, transaction time, conflict and supersede.

These helpers are pure/domain-level so both application services and
infrastructure timeline adapters can share one implementation. They never
import framework or storage modules; the memory store is passed in by callers.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable

from app.domain.ids import iso_now
from app.domain.models.memory import (
    KNOWLEDGE_MEMORY,
    PROJECT_MEMORY,
    USER_PROFILE,
    MemoryItem,
)
from app.domain.text import tokenize

# Only durable fact/preference types take part in automatic conflict detection.
CONFLICT_MEMORY_TYPES = frozenset({USER_PROFILE, PROJECT_MEMORY, KNOWLEDGE_MEMORY})
CONFLICT_SIMILARITY_THRESHOLD = 0.55
SAME_SLOT_SIMILARITY_THRESHOLD = 0.40
PREFERENCE_SLOT_SIMILARITY_THRESHOLD = 0.30

_PREFERENCE_RE = re.compile(
    r"^\s*(?:我|用户|本人|该用户)?(?:的)?(?:最)?"
    r"(?P<verb>不喜欢|喜欢用|喜欢|偏好|偏爱|习惯用|习惯|常用|讨厌|避免|默认用|默认|倾向)"
)
_PREFERENCE_EN_RE = re.compile(
    r"^\s*(?:(?:the\s+)?user\s+|i\s+|we\s+)?"
    r"(?P<verb>prefer|like|favorite|favourite|default|avoid)s?\b",
    re.IGNORECASE,
)
_KV_RE = re.compile(r"^\s*([^：:，,。.;；\n]{1,24})\s*[：:]")
_IS_RE = re.compile(r"^([^，,。.;；\n]{1,16}?)(?:是|为)(.+)$")


def parse_datetime(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = datetime.fromisoformat(
                    text.replace(" ", "T").replace("Z", "+00:00")
                )
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_window(spec: Any) -> tuple[datetime | None, datetime | None, bool]:
    """Return (start, end, point) for a flexible time filter spec."""

    if spec is None:
        return None, None, None
    if isinstance(spec, dict):
        point_raw = spec.get("at", spec.get("as_of"))
        if point_raw is not None:
            point = parse_datetime(point_raw)
            return point, point, point
        start = spec.get(
            "start", spec.get("from", spec.get("gte", spec.get("after")))
        )
        end = spec.get("end", spec.get("to", spec.get("lte", spec.get("before"))))
        return parse_datetime(start), parse_datetime(end), None
    if isinstance(spec, (list, tuple)) and len(spec) == 2:
        return parse_datetime(spec[0]), parse_datetime(spec[1]), None
    point = parse_datetime(spec)
    if point is not None:
        return point, point, point
    return None, None, None


def validity_bounds(item: MemoryItem) -> tuple[str | None, str | None]:
    metadata = item.metadata or {}
    start = item.valid_time or item.created_at
    end = (
        metadata.get("valid_until")
        or metadata.get("valid_to")
        or metadata.get("invalid_at")
    )
    return start, (str(end) if end is not None else None)


def is_validity_expired(item: MemoryItem, now: Any = None) -> bool:
    _start, end = validity_bounds(item)
    end_dt = parse_datetime(end)
    if end_dt is None:
        return False
    current = parse_datetime(now) if now is not None else datetime.now(timezone.utc)
    return current is not None and end_dt <= current


def matches_valid_time(item: MemoryItem, spec: Any) -> bool:
    if spec is None:
        return True
    start, end, point = _parse_window(spec)
    if start is None and end is None:
        return True
    v_start_dt = parse_datetime(item.valid_time or item.created_at)
    _v_start, v_end = validity_bounds(item)
    v_end_dt = parse_datetime(v_end)
    if point is not None:
        if v_start_dt is not None and v_start_dt > point:
            return False
        if v_end_dt is not None and v_end_dt < point:
            return False
        return True
    if end is not None and v_start_dt is not None and v_start_dt > end:
        return False
    if start is not None:
        if v_end_dt is None:
            # No explicit end: treat the range as a regular field filter.
            if v_start_dt is not None and v_start_dt < start:
                return False
        elif v_end_dt < start:
            return False
    return True


def matches_transaction_time(item: MemoryItem, spec: Any) -> bool:
    if spec is None:
        return True
    start, end, point = _parse_window(spec)
    if start is None and end is None:
        return True
    tx_dt = parse_datetime(item.transaction_time or item.created_at)
    if point is not None:
        return tx_dt is None or tx_dt <= point
    if tx_dt is None:
        return False
    if start is not None and tx_dt < start:
        return False
    if end is not None and tx_dt > end:
        return False
    return True


def matches_time_range(item: MemoryItem, spec: Any) -> bool:
    if spec is None:
        return True
    if isinstance(spec, dict):
        field = str(spec.get("field") or "updated_at").rsplit(".", 1)[-1]
        if field == "valid_time":
            return matches_valid_time(item, spec)
        if field == "transaction_time":
            return matches_transaction_time(item, spec)
        if field not in {"created_at", "updated_at"}:
            return False
        start, end, point = _parse_window(spec)
        value = parse_datetime(getattr(item, field, None))
        if value is None:
            return False
        if point is not None:
            return value <= point
        if start is not None and value < start:
            return False
        if end is not None and value > end:
            return False
        return True
    # list/tuple/str specs filter the update timestamp by default.
    start, end, point = _parse_window(spec)
    value = parse_datetime(item.updated_at or item.created_at)
    if value is None:
        return False
    if point is not None:
        return value <= point
    if start is not None and value < start:
        return False
    if end is not None and value > end:
        return False
    return True


def temporal_filters_ok(
    item: MemoryItem,
    *,
    valid_time: Any = None,
    transaction_time: Any = None,
    time_range: Any = None,
) -> bool:
    return (
        matches_valid_time(item, valid_time)
        and matches_transaction_time(item, transaction_time)
        and matches_time_range(item, time_range)
    )


def subject_slot(text: str) -> tuple[str, str] | None:
    """Best-effort (kind, slot) signature used to spot updated facts."""

    normalized = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not normalized:
        return None
    match = _PREFERENCE_RE.match(normalized[:32])
    if match:
        return "preference", match.group("verb")
    match = _PREFERENCE_EN_RE.match(normalized[:64])
    if match:
        return "preference", match.group("verb").casefold()
    match = _KV_RE.match(normalized)
    if match:
        return "kv", re.sub(r"\s+", "", match.group(1))
    match = _IS_RE.match(normalized)
    if match:
        return "is", re.sub(r"\s+", "", match.group(1))
    return None


def conflict_similarity(left: str, right: str) -> float:
    left_tokens = set(tokenize(left or ""))
    right_tokens = set(tokenize(right or ""))
    if not left_tokens or not right_tokens:
        return 0.0
    overlap = len(left_tokens & right_tokens)
    if not overlap:
        return 0.0
    jaccard = overlap / len(left_tokens | right_tokens)
    containment = overlap / min(len(left_tokens), len(right_tokens))
    return max(0.0, min(1.0, max(jaccard, containment * 0.9)))


def detect_temporal_conflicts(
    new_content: str,
    new_memory_type: str,
    candidates: Iterable[MemoryItem],
    *,
    allow_general: bool = True,
) -> list[tuple[MemoryItem, float, str]]:
    """Return (item, similarity, reason) for same-scope conflicting facts."""

    if new_memory_type not in CONFLICT_MEMORY_TYPES:
        return []
    new_slot = subject_slot(new_content)
    conflicts: list[tuple[MemoryItem, float, str]] = []
    new_normalized = (new_content or "").strip().lower()
    for item in candidates:
        if item.memory_type != new_memory_type:
            continue
        # Exact duplicates stay on the existing dedup path.
        if new_normalized == (item.content or "").strip().lower():
            continue
        similarity = conflict_similarity(new_content, item.content)
        slot = subject_slot(item.content)
        same_slot = bool(new_slot and slot and new_slot == slot)
        if (
            same_slot
            and new_slot is not None
            and new_slot[0] == "preference"
            and similarity >= PREFERENCE_SLOT_SIMILARITY_THRESHOLD
        ):
            conflicts.append(
                (item, round(similarity, 4), f"same_preference_slot:{new_slot[1]}")
            )
        elif same_slot and similarity >= SAME_SLOT_SIMILARITY_THRESHOLD:
            conflicts.append(
                (item, round(similarity, 4), f"same_slot:{new_slot[1]}")
            )
        elif allow_general and similarity >= CONFLICT_SIMILARITY_THRESHOLD:
            conflicts.append((item, round(similarity, 4), "high_text_similarity"))
    conflicts.sort(key=lambda entry: entry[1], reverse=True)
    return conflicts


def apply_supersede(
    store: Any,
    old: MemoryItem,
    new: MemoryItem,
    *,
    reason: str = "new_fact",
    conflict: bool = False,
    now: str | None = None,
) -> MemoryItem:
    """Mark old as superseded (never delete) and record both lineage edges."""

    timestamp = now or iso_now()
    metadata = dict(old.metadata or {})
    timeline_meta = metadata.get("timeline")
    timeline_meta = dict(timeline_meta) if isinstance(timeline_meta, dict) else {}
    timeline_meta.update(
        {
            "superseded_by": new.id,
            "superseded_at": timestamp,
            "supersede_reason": reason,
            "conflict": bool(conflict),
            "previous_status": old.status,
        }
    )
    metadata["timeline"] = timeline_meta
    if new.valid_time:
        metadata["valid_until"] = new.valid_time
    updated = store.update(
        old.id,
        status="superseded",
        superseded_by=new.id,
        transaction_time=timestamp,
        metadata=metadata,
    )
    try:
        store.add_lineage(
            tenant_id=old.tenant_id,
            child_type="memory",
            child_id=new.id,
            parent_type="memory",
            parent_id=old.id,
            relation="supersedes",
            depth=1,
            metadata={"reason": reason, "conflict": bool(conflict)},
        )
        store.add_lineage(
            tenant_id=old.tenant_id,
            child_type="memory",
            child_id=old.id,
            parent_type="memory",
            parent_id=new.id,
            relation="superseded_by",
            depth=1,
            metadata={"reason": reason, "conflict": bool(conflict)},
        )
    except Exception:
        pass
    return updated


__all__ = [
    "CONFLICT_MEMORY_TYPES",
    "CONFLICT_SIMILARITY_THRESHOLD",
    "apply_supersede",
    "conflict_similarity",
    "detect_temporal_conflicts",
    "is_validity_expired",
    "matches_time_range",
    "matches_transaction_time",
    "matches_valid_time",
    "parse_datetime",
    "subject_slot",
    "temporal_filters_ok",
    "validity_bounds",
]
