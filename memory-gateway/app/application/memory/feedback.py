"""V3 feedback learning helpers: bounded effects and negative-signal thresholds."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.domain.ids import iso_after, iso_now

FEEDBACK_EFFECTS: dict[str, dict[str, float]] = {
    "adopted": {"importance": 0.08, "confidence": 0.10},
    "corrected": {"importance": 0.02, "confidence": 0.03},
    "rejected": {"importance": -0.15, "confidence": -0.12},
}

# A single rejected signal is never a permanent taboo. Only repeated signals
# with enough aggregate confidence activate a negative state, which expires
# and can be revoked by positive feedback.
NEGATIVE_FEEDBACK_THRESHOLD = 3
NEGATIVE_FEEDBACK_CONFIDENCE_THRESHOLD = 0.7
NEGATIVE_FEEDBACK_TTL_DAYS = 30
DEFAULT_FEEDBACK_CONFIDENCE = 0.75


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def negative_feedback_state(metadata: dict[str, Any] | None) -> dict[str, Any]:
    raw = (metadata or {}).get("negative_feedback")
    return dict(raw) if isinstance(raw, dict) else {}


def negative_feedback_active(item: Any, now: Any = None) -> bool:
    metadata = getattr(item, "metadata", None) or {}
    negative = negative_feedback_state(metadata)
    if not negative.get("active"):
        return False
    expires_at = _parse_datetime(negative.get("expires_at"))
    current = _parse_datetime(now) if now is not None else datetime.now(timezone.utc)
    if expires_at is not None and current is not None and expires_at <= current:
        return False
    return True


def apply_feedback_effect(
    item: Any,
    feedback: str,
    detail: dict[str, Any] | None = None,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    normalized = (feedback or "").strip().lower()
    if normalized not in FEEDBACK_EFFECTS:
        raise ValueError("feedback must be one of: adopted, corrected, rejected")
    detail_data = dict(detail or {})
    timestamp = now or iso_now()
    current_dt = _parse_datetime(timestamp)

    before_importance = float(getattr(item, "importance", 0.5) or 0.0)
    raw_confidence = getattr(item, "confidence", None)
    before_confidence = (
        float(raw_confidence) if raw_confidence is not None else 0.5
    )
    effect = FEEDBACK_EFFECTS[normalized]
    after_importance = round(
        _clamp(before_importance + effect["importance"]), 4
    )
    after_confidence = round(
        _clamp(before_confidence + effect["confidence"]), 4
    )

    metadata = dict(getattr(item, "metadata", None) or {})
    negative = negative_feedback_state(metadata)
    expires_at = _parse_datetime(negative.get("expires_at"))
    if (
        negative
        and expires_at is not None
        and current_dt is not None
        and expires_at <= current_dt
    ):
        negative = {}

    if normalized == "rejected":
        reject_count = int(negative.get("reject_count", 0) or 0) + 1
        raw_signal = detail_data.get("confidence", DEFAULT_FEEDBACK_CONFIDENCE)
        try:
            signal_confidence = _clamp(float(raw_signal))
        except (TypeError, ValueError):
            signal_confidence = DEFAULT_FEEDBACK_CONFIDENCE
        confidence_total = (
            float(negative.get("confidence_total", 0.0) or 0.0)
            + signal_confidence
        )
        mean_confidence = confidence_total / max(1, reject_count)
        active = (
            reject_count >= NEGATIVE_FEEDBACK_THRESHOLD
            and mean_confidence >= NEGATIVE_FEEDBACK_CONFIDENCE_THRESHOLD
        )
        negative.update(
            {
                "reject_count": reject_count,
                "confidence_total": round(confidence_total, 4),
                "negative_confidence": round(mean_confidence, 4),
                "last_rejected_at": timestamp,
                "expires_at": iso_after(NEGATIVE_FEEDBACK_TTL_DAYS * 86400),
                "active": bool(active),
                "revoked": False,
                "threshold": {
                    "count": NEGATIVE_FEEDBACK_THRESHOLD,
                    "confidence": NEGATIVE_FEEDBACK_CONFIDENCE_THRESHOLD,
                },
            }
        )
        if active:
            negative.setdefault("taboo_at", timestamp)
    elif normalized in {"adopted", "corrected"}:
        # Positive feedback revokes an active negative state (可撤销).
        if negative:
            negative.update(
                {
                    "active": False,
                    "revoked": True,
                    "revoked_at": timestamp,
                    "reject_count": 0,
                    "confidence_total": 0.0,
                    "negative_confidence": 0.0,
                }
            )

    if negative:
        negative["updated_at"] = timestamp
        metadata["negative_feedback"] = negative
    feedback_count = int(metadata.get("feedback_count", 0) or 0) + 1
    metadata["feedback_count"] = feedback_count
    metadata["last_feedback"] = {
        "feedback": normalized,
        "at": timestamp,
        "confidence": detail_data.get("confidence"),
    }
    return {
        "importance": after_importance,
        "confidence": after_confidence,
        "importance_before": round(before_importance, 4),
        "confidence_before": round(before_confidence, 4),
        "importance_delta": round(after_importance - before_importance, 4),
        "confidence_delta": round(after_confidence - before_confidence, 4),
        "metadata": metadata,
        "negative_feedback": negative or None,
        "negative_active": bool(negative.get("active"))
        and not (
            normalized not in {"rejected"}
            and not negative.get("active")
        ),
        "feedback_count": feedback_count,
    }


__all__ = [
    "FEEDBACK_EFFECTS",
    "NEGATIVE_FEEDBACK_CONFIDENCE_THRESHOLD",
    "NEGATIVE_FEEDBACK_THRESHOLD",
    "NEGATIVE_FEEDBACK_TTL_DAYS",
    "apply_feedback_effect",
    "negative_feedback_active",
];
