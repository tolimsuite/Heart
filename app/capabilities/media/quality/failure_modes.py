"""V3-3 structured failure_modes -> retry_action library (optional JSON)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

BUILTIN_FAILURE_MODES: dict[str, dict[str, Any]] = {
    "违和感": {"retry_action": "rewrite_prompt", "retryable": True, "priority": 20},
    "错位": {"retry_action": "split_scene", "retryable": True, "priority": 30},
    "音画不同步": {"retry_action": "regenerate_audio", "retryable": True, "priority": 25},
    "穿模": {"retry_action": "change_seed", "retryable": True, "priority": 30},
    "闪烁": {"retry_action": "reduce_motion", "retryable": True, "priority": 25},
    "多余肢体": {"retry_action": "change_seed", "retryable": True, "priority": 30},
    "字幕乱码": {"retry_action": "re_align_subtitle", "retryable": True, "priority": 20},
    "文本幻觉/格式错误": {"retry_action": "rewrite_prompt", "retryable": True, "priority": 20},
    "图像畸变/OCR乱码": {"retry_action": "local_rerun", "retryable": True, "priority": 30},
    "音频噪声/静音/时长不匹配": {"retry_action": "regenerate_audio", "retryable": True, "priority": 25},
    "跨模态不一致": {"retry_action": "split_scene", "retryable": True, "priority": 25},
    "拆解产物低质": {"retry_action": "local_rerun", "retryable": True, "priority": 30},
    "上下文不一致": {"retry_action": "re_inject_memory", "retryable": True, "priority": 20},
    "内容安全风险": {"retry_action": "human_review", "retryable": False, "priority": 1},
}

FAILURE_RETRY_ACTIONS: tuple[str, ...] = (
    "rewrite_prompt",
    "reduce_motion",
    "change_seed",
    "split_scene",
    "regenerate_audio",
    "re_align_subtitle",
    "re_inject_memory",
    "local_rerun",
    "human_review",
)

DEFAULT_FAILURE_ACTION: dict[str, Any] = {
    "retry_action": "human_review",
    "retryable": False,
    "priority": 0,
}


class FailureModeLibrary:
    def __init__(
        self,
        modes: Mapping[str, Mapping[str, Any]] | None = None,
        default: Mapping[str, Any] | None = None,
        *,
        source: str = "builtin",
        degraded: bool = False,
        degradation_reason: str | None = None,
    ) -> None:
        self.modes: dict[str, dict[str, Any]] = {}
        for name, spec in (modes or BUILTIN_FAILURE_MODES).items():
            entry = dict(DEFAULT_FAILURE_ACTION)
            entry.update(dict(spec or {}))
            entry["retry_action"] = str(
                entry.get("retry_action") or "human_review"
            )
            entry["retryable"] = bool(entry.get("retryable"))
            self.modes[str(name)] = entry
        self.default = dict(DEFAULT_FAILURE_ACTION)
        self.default.update(dict(default or {}))
        self.source = source
        self.degraded = bool(degraded)
        self.degradation_reason = degradation_reason

    @classmethod
    def builtin(cls) -> "FailureModeLibrary":
        return cls(
            BUILTIN_FAILURE_MODES,
            DEFAULT_FAILURE_ACTION,
            source="builtin",
        )

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any],
        *,
        source: str = "config",
        degraded: bool = False,
        degradation_reason: str | None = None,
    ) -> "FailureModeLibrary":
        raw_modes = payload.get("failure_modes", payload.get("modes", {}))
        if not isinstance(raw_modes, Mapping) or not raw_modes:
            raise ValueError("failure_mode_library_empty")
        modes: dict[str, dict[str, Any]] = {}
        for name, spec in raw_modes.items():
            if isinstance(spec, str):
                spec = {"retry_action": spec, "retryable": True}
            if not isinstance(spec, Mapping):
                continue
            entry = dict(spec)
            if "retry_action" not in entry:
                continue
            modes[str(name)] = entry
        if not modes:
            raise ValueError("failure_mode_library_no_valid_entries")
        default = payload.get("default")
        return cls(
            modes,
            default if isinstance(default, Mapping) else DEFAULT_FAILURE_ACTION,
            source=source,
            degraded=degraded,
            degradation_reason=degradation_reason,
        )

    @classmethod
    def load(cls, path: Path | str | None) -> "FailureModeLibrary":
        if not path:
            fallback = cls.builtin()
            fallback.degraded = True
            fallback.degradation_reason = "missing_config:failure_mode_library_path"
            return fallback
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("failure_mode_library_not_mapping")
            return cls.from_payload(raw)
        except Exception as exc:
            fallback = cls.builtin()
            fallback.degraded = True
            fallback.degradation_reason = (
                f"failure_mode_library_fallback:builtin:{type(exc).__name__}"
            )
            return fallback

    def _entry(self, mode: str) -> dict[str, Any]:
        spec = self.modes.get(str(mode))
        if spec is None:
            spec = self.default
        return {
            "failure_mode": str(mode),
            "retry_action": str(spec.get("retry_action") or "human_review"),
            "retryable": bool(spec.get("retryable")),
            "priority": int(spec.get("priority") or 0),
        }

    def action_for(self, mode: str) -> str:
        return self._entry(mode)["retry_action"]

    def is_retryable(self, failure_modes: Iterable[str] | None) -> bool:
        values = [str(item) for item in (failure_modes or []) if str(item).strip()]
        if not values:
            return False
        return all(self._entry(mode)["retryable"] for mode in values)

    def resolve(self, failure_modes: Iterable[str] | None) -> dict[str, Any]:
        values = [str(item) for item in (failure_modes or []) if str(item).strip()]
        matched = [self._entry(mode) for mode in values]
        if not matched:
            return {
                "retry_action": "none",
                "retryable": False,
                "failure_modes": [],
                "matched": [],
                "source": self.source,
                "degraded": self.degraded,
                "degradation_reason": self.degradation_reason,
            }
        non_retryable = [item for item in matched if not item["retryable"]]
        if non_retryable:
            chosen = sorted(
                non_retryable, key=lambda item: (item["priority"], item["failure_mode"])
            )[0]
            retryable = False
        else:
            chosen = sorted(
                matched, key=lambda item: (item["priority"], item["failure_mode"])
            )[0]
            retryable = True
        return {
            "retry_action": chosen["retry_action"],
            "retryable": retryable,
            "failure_modes": values,
            "matched": matched,
            "source": self.source,
            "degraded": self.degraded,
            "degradation_reason": self.degradation_reason,
        }


def resolve_failure_library_path(settings: Any) -> Path:
    configured = getattr(settings, "failure_mode_library_path", None)
    if configured:
        return Path(configured).expanduser()
    harness_dir = Path(getattr(settings, "harness_dir", "configs/harness"))
    candidates = [
        harness_dir.parent / "quality" / "failure_modes.json",
        Path(getattr(settings, "base_dir", ".")) / "configs" / "quality" / "failure_modes.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[-1]


__all__ = [
    "BUILTIN_FAILURE_MODES",
    "DEFAULT_FAILURE_ACTION",
    "FAILURE_RETRY_ACTIONS",
    "FailureModeLibrary",
    "resolve_failure_library_path",
]
