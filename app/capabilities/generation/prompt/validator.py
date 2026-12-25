from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.capabilities.generation.prompt.harness import HarnessProfile, HarnessResult
from app.capabilities.generation.prompt.parser import PromptSchema


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    passed: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class PromptValidationError(Exception):
    def __init__(
        self,
        errors: list[str],
        checks: list[dict[str, Any]] | None = None,
    ) -> None:
        self.errors = list(errors)
        self.checks = list(checks or [])
        detail = "; ".join(self.errors)
        super().__init__(f"prompt validation failed: {detail}")


def material_references(references: list[Any] | None) -> list[Any]:
    """Return input references that constrain model capabilities.

    Memory annotations are injected into ``PromptSchema.references`` so the
    harness can render recalled context, but they are not image/video inputs
    and must not require a model to support reference-media capabilities.
    """
    material: list[Any] = []
    for reference in references or []:
        if isinstance(reference, dict):
            reference_type = str(
                reference.get("type") or reference.get("kind") or ""
            ).strip().casefold()
            if reference_type == "memory":
                continue
        material.append(reference)
    return material


def audio_track_capability_applies(profile: Any) -> bool:
    """Return whether ``supports_audio`` gates a prompt's audio intent.

    The model-registry ``supports_audio`` flag describes a video output's
    optional audio track. It is not an output-modality flag: audio products
    (TTS/music/ASR), text, image and 3D products report it as false because
    an audio track is not applicable to them. Prompt wording about sound is
    content for those products and must not be rejected as an unsupported
    audio-track request. Only video harness products use this capability
    gate; unknown/legacy products keep the previous behaviour.
    """

    capabilities = getattr(profile, "capabilities", None)
    if isinstance(capabilities, dict):
        modalities = capabilities.get("output_modalities")
        if isinstance(modalities, (list, tuple, set)):
            normalized = {
                str(item).strip().casefold()
                for item in modalities
                if item is not None and str(item).strip()
            }
            if normalized:
                return "video" in normalized
    product = str(getattr(profile, "product", "") or "").strip().casefold()
    if product.endswith(".video"):
        return True
    if product.endswith((".audio", ".text", ".image", ".embedding", ".3d")):
        return False
    return True


class PromptValidator:
    """Pre-provider validation of harness output against the product profile."""

    def validate(
        self,
        schema: PromptSchema,
        profile: HarnessProfile,
        harness_result: HarnessResult,
    ) -> ValidationResult:
        checks: list[dict[str, Any]] = []
        errors: list[str] = []

        rendered_prompt = harness_result.rendered_prompt.strip()
        self._record(
            checks,
            errors,
            name="rendered_prompt_non_empty",
            passed=bool(rendered_prompt),
            message="rendered_prompt must not be empty",
        )
        vendor_value = getattr(harness_result, "vendor_prompt", None)
        vendor_prompt = str(
            vendor_value if vendor_value is not None else rendered_prompt
        ).strip()
        self._record(
            checks,
            errors,
            name="vendor_prompt_non_empty",
            passed=bool(vendor_prompt),
            message="vendor_prompt must not be empty",
        )

        params = harness_result.params
        duration_values: list[tuple[str, Any]] = [("schema", schema.duration_ms)]
        if "duration_ms" in params:
            duration_values.append(("params", params["duration_ms"]))
        duration_bounds = self._duration_bounds(profile.capabilities)
        if duration_bounds is None:
            # Text/image/audio harnesses legitimately have no duration range.
            # Keep the check recorded as not-applicable instead of failing.
            self._record(
                checks,
                errors,
                name="duration_within_capabilities",
                passed=True,
                message="not applicable: harness has no duration range",
                details={"not_applicable": True},
            )
        else:
            minimum, maximum = duration_bounds
            normalized_durations: list[tuple[str, Any]] = []
            duration_valid = True
            for source, raw_duration in duration_values:
                try:
                    duration_value = int(raw_duration)
                    duration_in_range = minimum <= duration_value <= maximum
                except (TypeError, ValueError):
                    duration_value = raw_duration
                    duration_in_range = False
                normalized_durations.append((source, duration_value))
                duration_valid = duration_valid and duration_in_range
            self._record(
                checks,
                errors,
                name="duration_within_capabilities",
                passed=duration_valid,
                message=(
                    f"duration_ms outside capabilities [{minimum}, {maximum}]: "
                    f"{normalized_durations}"
                ),
                details={
                    "duration_ms": {
                        source: value for source, value in normalized_durations
                    },
                    "minimum": minimum,
                    "maximum": maximum,
                },
            )

        aspect_values = {"schema": schema.aspect_ratio}
        if "aspect_ratio" in params:
            aspect_values["params"] = str(params["aspect_ratio"])
        allowed_ratios = self._allowed_values(
            profile.capabilities,
            ("aspect_ratios", "aspectRatio", "ratios"),
        )
        normalized_allowed_ratios = {
            self._normalize_ratio(ratio) for ratio in allowed_ratios
        }
        ratio_supported = (
            all(
                self._normalize_ratio(str(aspect_value)) in normalized_allowed_ratios
                for aspect_value in aspect_values.values()
            )
            if allowed_ratios
            else True
        )
        self._record(
            checks,
            errors,
            name="aspect_ratio_supported",
            passed=ratio_supported,
            message=(
                "not applicable: harness has no aspect-ratio capability"
                if not allowed_ratios
                else f"aspect_ratio {aspect_values!r} is not supported by capabilities {allowed_ratios!r}"
            ),
            details={"aspect_ratio": aspect_values, "allowed": allowed_ratios},
        )

        raw_resolution = str(params.get("resolution", "")).strip()
        resolution = self._normalize_resolution(raw_resolution)
        allowed_resolutions = self._allowed_values(
            profile.capabilities,
            ("resolutions", "resolution", "video_resolutions"),
        )
        normalized_allowed_resolutions = {
            self._normalize_resolution(value) for value in allowed_resolutions
        }
        resolution_supported = (
            resolution in normalized_allowed_resolutions
            if allowed_resolutions
            else True
        )
        self._record(
            checks,
            errors,
            name="resolution_supported",
            passed=resolution_supported,
            message=(
                "not applicable: harness has no resolution capability"
                if not allowed_resolutions
                else f"resolution {raw_resolution!r} is not supported by capabilities {allowed_resolutions!r}"
            ),
            details={
                "resolution": raw_resolution,
                "normalized_resolution": resolution,
                "allowed": allowed_resolutions,
                "normalized_allowed": sorted(normalized_allowed_resolutions),
            },
        )

        capabilities = (
            profile.capabilities if isinstance(profile.capabilities, dict) else {}
        )
        audio_requested = bool(
            isinstance(schema.audio, dict) and schema.audio.get("enabled")
        )
        if (
            capabilities.get("supports_audio") is False
            and audio_requested
            and audio_track_capability_applies(profile)
        ):
            self._record(
                checks,
                errors,
                name="audio_supported",
                passed=False,
                message="audio requested but selected harness capabilities do not support audio",
            )
        if capabilities.get("supports_reference_image") is False and material_references(schema.references):
            self._record(
                checks,
                errors,
                name="reference_image_supported",
                passed=False,
                message="references requested but selected harness capabilities do not support reference images",
            )
        first_last_requested = any(
            isinstance(reference, dict)
            and any(
                marker in str(
                    reference.get("type") or reference.get("kind") or ""
                ).casefold()
                for marker in ("first_last", "first_frame", "last_frame")
            )
            for reference in schema.references
        )
        if (
            capabilities.get("supports_first_last_frame") is False
            and first_last_requested
        ):
            self._record(
                checks,
                errors,
                name="first_last_frame_supported",
                passed=False,
                message="first/last frame requested but selected harness capabilities do not support it",
            )

        constraints = self._constraint_set(schema, profile, harness_result)
        sync_rules = params.get("sync_rules")
        if not isinstance(sync_rules, dict):
            sync_rules = profile.sync_rules
        sync_valid = "音画不同步" in constraints and self._has_sync_rule(sync_rules)
        self._record(
            checks,
            errors,
            name="audio_visual_sync_constraint",
            passed=sync_valid,
            message=(
                "audio/video sync validation requires the '音画不同步' negative "
                "constraint and effective sync_rules"
            ),
            details={
                "has_sync_constraint": "音画不同步" in constraints,
                "sync_rules": sync_rules,
            },
        )

        self._record(
            checks,
            errors,
            name="prompt_enhanced",
            passed=schema.enhanced is True,
            message="prompt must be enhanced before harness validation",
        )

        if errors:
            raise PromptValidationError(errors, checks)
        return ValidationResult(passed=True, checks=checks, errors=[])

    @staticmethod
    def _record(
        checks: list[dict[str, Any]],
        errors: list[str],
        *,
        name: str,
        passed: bool,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        check: dict[str, Any] = {
            "name": name,
            "passed": passed,
            "message": "ok" if passed else message,
        }
        if details is not None:
            check["details"] = details
        checks.append(check)
        if not passed:
            errors.append(message)

    @staticmethod
    def _constraint_set(
        schema: PromptSchema,
        profile: HarnessProfile,
        harness_result: HarnessResult,
    ) -> set[str]:
        values: list[Any] = []
        values.extend(schema.negative_constraints)
        values.extend(profile.negative_constraints)
        result_values = harness_result.params.get("negative_constraints")
        if isinstance(result_values, list):
            values.extend(result_values)
        return {str(value).strip() for value in values if str(value).strip()}

    @classmethod
    def _duration_bounds(
        cls, capabilities: dict[str, Any]
    ) -> tuple[int, int] | None:
        for key in (
            "duration_ms",
            "duration",
            "duration_range",
            "duration_range_ms",
            "duration_bounds",
            "duration_limits",
        ):
            if key not in capabilities:
                continue
            bounds = cls._parse_bounds(capabilities[key])
            if bounds is not None:
                return bounds

        minimum = cls._first_number(
            capabilities,
            (
                "min_duration_ms",
                "minimum_duration_ms",
                "duration_min_ms",
                "min_duration",
                "minimum_duration",
            ),
        )
        maximum = cls._first_number(
            capabilities,
            (
                "max_duration_ms",
                "maximum_duration_ms",
                "duration_max_ms",
                "max_duration",
                "maximum_duration",
            ),
        )
        if minimum is not None and maximum is not None:
            return int(minimum), int(maximum)
        return None

    @classmethod
    def _parse_bounds(cls, value: Any) -> tuple[int, int] | None:
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            minimum = cls._to_number(value[0])
            maximum = cls._to_number(value[1])
            if minimum is not None and maximum is not None:
                return int(minimum), int(maximum)
            return None
        if isinstance(value, dict):
            minimum = cls._first_number(
                value, ("min", "min_ms", "minimum", "minimum_ms", "lower", "start")
            )
            maximum = cls._first_number(
                value, ("max", "max_ms", "maximum", "maximum_ms", "upper", "end")
            )
            if minimum is not None and maximum is not None:
                return int(minimum), int(maximum)
            return None
        if isinstance(value, str):
            numbers = [
                cls._to_number(item)
                for item in re.findall(r"\d+(?:\.\d+)?", value)
            ]
            numbers = [number for number in numbers if number is not None]
            if len(numbers) >= 2:
                return int(numbers[0]), int(numbers[1])
        return None

    @classmethod
    def _first_number(cls, mapping: dict[str, Any], keys: tuple[str, ...]) -> float | None:
        lowered = {str(key).casefold(): value for key, value in mapping.items()}
        for key in keys:
            if key.casefold() in lowered:
                return cls._to_number(lowered[key.casefold()])
        return None

    @staticmethod
    def _to_number(value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _allowed_values(
        cls, capabilities: dict[str, Any], keys: tuple[str, ...]
    ) -> list[str]:
        value: Any = None
        for key in keys:
            if key in capabilities:
                value = capabilities[key]
                break
        if value is None:
            return []
        if isinstance(value, str):
            return [
                item.strip()
                for item in value.replace(";", ",").split(",")
                if item.strip()
            ]
        if isinstance(value, dict):
            return [str(key) for key, enabled in value.items() if enabled]
        if isinstance(value, (list, tuple, set)):
            result: list[str] = []
            for item in value:
                if isinstance(item, str):
                    result.append(item)
                elif isinstance(item, dict):
                    selected = (
                        item.get("name")
                        or item.get("resolution")
                        or item.get("ratio")
                        or item.get("value")
                        or item.get("label")
                    )
                    if isinstance(selected, str):
                        result.append(selected)
            return result
        return []

    @staticmethod
    def _normalize_ratio(value: str) -> str:
        normalized = value.strip().replace("：", ":").replace(" ", "")
        match = re.fullmatch(
            r"(\d{1,2}(?:\.\d+)?)[xX](\d{1,2}(?:\.\d+)?)", normalized
        )
        if match:
            return f"{match.group(1)}:{match.group(2)}"
        return normalized

    @staticmethod
    def _normalize_resolution(value: str) -> str:
        return value.strip().casefold()

    @classmethod
    def _has_sync_rule(cls, rules: Any) -> bool:
        if not isinstance(rules, dict) or not rules:
            return False
        for key, value in rules.items():
            normalized_key = str(key).casefold()
            sync_related = any(
                token in normalized_key
                for token in (
                    "sync",
                    "alignment",
                    "lip",
                    "音画",
                    "对齐",
                    "口型",
                )
            )
            if isinstance(value, str):
                normalized_value = value.casefold()
                sync_related = sync_related or any(
                    token in normalized_value
                    for token in (
                        "sync",
                        "alignment",
                        "aligned",
                        "lip",
                        "音画",
                        "对齐",
                        "口型",
                    )
                )
            if not sync_related:
                if isinstance(value, dict):
                    nested = cls._has_sync_rule(value)
                    if nested:
                        return True
                continue
            if isinstance(value, bool) and value:
                return True
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if value >= 0:
                    return True
            if isinstance(value, str) and value.strip().casefold() not in {
                "",
                "none",
                "off",
                "disabled",
                "false",
                "0",
            }:
                return True
            if isinstance(value, (list, dict)) and value:
                return True
        return False
