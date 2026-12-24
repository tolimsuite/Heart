"""Validation of capability parameters against registry definitions.

Heart's model registry is the single source of truth for capability parameter
schemas. This module applies those schemas to already-resolved parameter
values; it performs no provider calls and depends only on the registry domain
models.
"""

from __future__ import annotations

from typing import Any

from app.domain.models.model_registry import ModelCapabilityDefinition

_BUILTIN_PARAMETER_ALIASES: frozenset[str] = frozenset(
    {
        "referenceImages",
        "referenceVideos",
        "referenceAudios",
        "image_references",
        "video_references",
        "audio_references",
        "imageUrl",
        "image_url",
        "imageUrls",
        "image_urls",
        "referenceImageUrl",
        "reference_image_url",
        "first_frame_url",
        "last_frame_url",
        "lastFrameImageUrl",
        "aspectRatio",
        "durationSeconds",
        "duration_seconds",
        "generate_audio",
        "generate_audio_switch",
        "quality",
        "options",
        "settings",
        "extra",
        "payload",
        "prompt",
        "materials",
        "model",
        "modelName",
        "model_name",
        "capabilityCode",
        "capability_code",
        "bindingCode",
        "binding_code",
        "images",
        "image_list",
        "imageList",
        "image",
        "videos",
        "video",
        "audios",
        "audio",
        "videoUrl",
        "video_url",
        "audioUrl",
        "audio_url",
        "referenceImageUrls",
        "reference_image_urls",
        "referenceVideoUrls",
        "reference_video_urls",
        "referenceAudioUrls",
        "reference_audio_urls",
        "referenceImage",
        "reference_image",
        "referenceVideo",
        "reference_video",
        "referenceAudio",
        "reference_audio",
        "firstFrameUrl",
        "lastFrameUrl",
        "first_frame_image_url",
        "last_frame_image_url",
        "duration",
        "duration_ms",
        "durationMs",
        "ratio",
        "negative_prompt",
        "negativePrompt",
    }
)

_TYPE_NAMES: tuple[tuple[type, str], ...] = (
    (bool, "boolean"),
    (int, "integer"),
    (float, "number"),
    (str, "string"),
    (list, "array"),
    (dict, "object"),
)

_MISSING = object()


class CapabilityParameterError(ValueError):
    """Raised when capability parameters violate a capability definition.

    The errors attribute contains every message collected by one validation
    pass so the caller can report them together instead of failing on the
    first problem.
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def validate_capability_parameters(
    definition: ModelCapabilityDefinition,
    resolved: dict[str, Any],
    supplied_keys: set[str] | None = None,
) -> None:
    """Validate resolved capability parameters against a definition.

    The resolved mapping maps a declared parameter name to its effective
    value. The caller resolves aliases and nesting before calling; prompt is
    passed as a regular key. supplied_keys is the set of capability parameter
    keys the user actually supplied and is used only for unknown-key
    detection.

    All problems are collected and raised together as
    CapabilityParameterError.
    """

    errors: list[str] = []
    parameters = [item for item in definition.parameters if isinstance(item, dict)]
    declared_names = {
        str(item.get("name") or "").strip()
        for item in parameters
        if str(item.get("name") or "").strip()
    }

    allowed_keys = _allowed_supplied_keys(definition, declared_names)
    if supplied_keys:
        for key in sorted({str(item) for item in supplied_keys}):
            if not key or key.startswith("_right_hand"):
                continue
            if key in allowed_keys:
                continue
            errors.append(f"unknown parameter '{key}'")

    for parameter in parameters:
        _validate_parameter(parameter, resolved, "", errors)

    for rule in definition.rules:
        if isinstance(rule, dict):
            _apply_rule(rule, resolved, errors)

    if errors:
        raise CapabilityParameterError(errors)


def _validate_parameter(
    parameter: dict[str, Any],
    container: dict[str, Any],
    path_prefix: str,
    errors: list[str],
) -> None:
    """Validate one declared parameter inside a containing object."""

    name = str(parameter.get("name") or "").strip()
    if not name:
        return
    path = f"{path_prefix}.{name}" if path_prefix else name
    value = container.get(name)
    required = bool(parameter.get("required"))

    if _is_empty(value):
        if required:
            errors.append(f"missing required parameter '{path}'")
            return
        if not isinstance(value, dict):
            return

    type_name = str(parameter.get("type") or "").strip().casefold()
    if type_name and not _type_matches(value, type_name):
        if not _coercible_choice(parameter, value, type_name):
            errors.append(
                f"invalid type for parameter '{path}': expected {type_name}, "
                f"got {_actual_type_name(value)}"
            )
            return

    _validate_choices(parameter, value, path, errors)
    _validate_bounds(parameter, value, path, errors)

    properties = parameter.get("properties")
    if isinstance(value, dict) and isinstance(properties, list) and properties:
        declared_children = {
            str(item.get("name") or "").strip()
            for item in properties
            if isinstance(item, dict)
        }
        declared_children.discard("")
        for child_key in value:
            child_name = str(child_key)
            if child_name not in declared_children:
                errors.append(f"unknown parameter '{path}.{child_name}'")
        for child in properties:
            if isinstance(child, dict):
                _validate_parameter(child, value, path, errors)


def _validate_choices(
    parameter: dict[str, Any],
    value: Any,
    path: str,
    errors: list[str],
) -> None:
    """Validate a value against a declared choice list using string equality."""

    choices = parameter.get("choices")
    if not isinstance(choices, list) or not choices:
        return
    allowed = {_stringify(item) for item in choices}
    if _stringify(value) not in allowed:
        errors.append(
            f"invalid value for parameter '{path}': {_display(value)} "
            f"is not one of {_choices_display(choices)}"
        )


def _validate_bounds(
    parameter: dict[str, Any],
    value: Any,
    path: str,
    errors: list[str],
) -> None:
    """Validate numeric minimum and maximum bounds."""

    numeric = _as_number(value)
    if numeric is None:
        return
    minimum = _as_number(parameter.get("minimum"))
    if minimum is not None and numeric < minimum:
        errors.append(f"parameter '{path}' must be >= {_display(minimum)}")
    maximum = _as_number(parameter.get("maximum"))
    if maximum is not None and numeric > maximum:
        errors.append(f"parameter '{path}' must be <= {_display(maximum)}")


def _apply_rule(
    rule: dict[str, Any],
    resolved: dict[str, Any],
    errors: list[str],
) -> None:
    """Apply one registry rule when its conditions match."""

    if not _rule_matches(rule, resolved):
        return
    label = str(rule.get("label") or "capability rule").strip() or "capability rule"
    actions = rule.get("actions")
    if not isinstance(actions, list):
        return
    for action in actions:
        if not isinstance(action, dict):
            continue
        field = str(action.get("field") or "").strip()
        operator = str(action.get("operator") or "").strip().casefold()
        if not field:
            continue
        value = _resolve_path(resolved, field)
        if operator == "forbidden":
            if value is not _MISSING and _is_present(value):
                errors.append(f"{label}: parameter '{field}' is not allowed")
        elif operator == "required":
            if value is _MISSING or not _is_present(value):
                errors.append(f"{label}: parameter '{field}' is required")
        elif operator == "choices":
            if value is _MISSING or not _is_present(value):
                continue
            choices = action.get("value")
            if not isinstance(choices, list) or not choices:
                continue
            allowed = {_stringify(item) for item in choices}
            if _stringify(value) not in allowed:
                errors.append(
                    f"{label}: invalid value for parameter '{field}': "
                    f"{_display(value)} is not one of {_choices_display(choices)}"
                )


def _rule_matches(rule: dict[str, Any], resolved: dict[str, Any]) -> bool:
    """Return whether a rule's conditions are positively satisfied.

    The all mode requires every condition to be true. The any mode requires at
    least one true condition. An indeterminate condition (for example
    materials.imageCount when the caller supplied no material summary) never
    makes a rule match.
    """

    conditions = rule.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        return False
    results: list[bool | None] = []
    for condition in conditions:
        if isinstance(condition, dict):
            results.append(_evaluate_condition(condition, resolved))
        else:
            return False
    mode = str(rule.get("match") or "all").strip().casefold()
    if mode == "any":
        return any(result is True for result in results)
    return all(result is True for result in results)


def _evaluate_condition(
    condition: dict[str, Any],
    resolved: dict[str, Any],
) -> bool | None:
    """Evaluate one rule condition, returning None when indeterminate."""

    field = str(condition.get("field") or "").strip()
    operator = str(condition.get("operator") or "").strip().casefold()
    if not field:
        return None
    value = _resolve_path(resolved, field)
    if value is _MISSING and field.startswith("materials."):
        return None
    if operator == "present":
        return value is not _MISSING and _is_present(value)
    if operator == "eq":
        if value is _MISSING:
            return False
        return _values_equal(value, condition.get("value"))
    if operator in {"gte", "gt"}:
        if value is _MISSING:
            return False
        actual = _as_number(value)
        expected = _as_number(condition.get("value"))
        if actual is None or expected is None:
            return None
        return actual >= expected if operator == "gte" else actual > expected
    return None


def _resolve_path(container: dict[str, Any], field: str) -> Any:
    """Resolve a dotted field path, returning _MISSING when it is absent."""

    current: Any = container
    for part in field.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _values_equal(left: Any, right: Any) -> bool:
    """Compare rule values without treating booleans as integers."""

    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    return left == right


def _allowed_supplied_keys(
    definition: ModelCapabilityDefinition,
    declared_names: set[str],
) -> set[str]:
    """Collect every parameter key that may legitimately be supplied."""

    allowed: set[str] = set(_BUILTIN_PARAMETER_ALIASES)
    for name in declared_names:
        _add_allowed_name(allowed, name)

    _collect_mapping_entries(allowed, _definition_extra(definition, "mappings"))
    parameter_mapping = _definition_extra(definition, "parameterMapping")
    if parameter_mapping is None:
        parameter_mapping = _definition_extra(definition, "parameter_mapping")
    _collect_parameter_mapping(allowed, parameter_mapping)
    fixed = _definition_extra(definition, "fixedParameters")
    if fixed is None:
        fixed = _definition_extra(definition, "fixed_parameters")
    if isinstance(fixed, dict):
        for key in fixed:
            _add_allowed_name(allowed, key)

    for binding in definition.bindings:
        _collect_mapping_entries(allowed, binding.mappings)
        _collect_parameter_mapping(allowed, binding.parameter_mapping)
        if isinstance(binding.fixed_parameters, dict):
            for key in binding.fixed_parameters:
                _add_allowed_name(allowed, key)
    return allowed


def _definition_extra(definition: ModelCapabilityDefinition, name: str) -> Any:
    """Read an optional definition attribute kept by extra allow."""

    extra = getattr(definition, "__pydantic_extra__", None)
    if isinstance(extra, dict) and name in extra:
        return extra[name]
    return getattr(definition, name, None)


def _collect_mapping_entries(allowed: set[str], mappings: Any) -> None:
    """Collect source and target names from field-mapping entries."""

    if not isinstance(mappings, (list, tuple)):
        return
    for entry in mappings:
        _add_allowed_name(allowed, _mapping_field(entry, "source"))
        _add_allowed_name(allowed, _mapping_field(entry, "target"))


def _mapping_field(entry: Any, name: str) -> Any:
    """Read one field from a mapping entry model or dictionary."""

    if isinstance(entry, dict):
        return entry.get(name)
    return getattr(entry, name, None)


def _collect_parameter_mapping(allowed: set[str], mapping: Any) -> None:
    """Collect source and target names from a parameter-mapping dictionary."""

    if not isinstance(mapping, dict):
        return
    for source, target in mapping.items():
        _add_allowed_name(allowed, source)
        if isinstance(target, str):
            _add_allowed_name(allowed, target)
        elif isinstance(target, dict):
            _add_allowed_name(allowed, target.get("target") or target.get("name"))


def _add_allowed_name(allowed: set[str], name: Any) -> None:
    """Add a name and its lowerCamelCase/root-path variants."""

    text = str(name or "").strip()
    if not text:
        return
    allowed.add(text)
    allowed.add(_camel(text))
    root = text.split(".", 1)[0].split("[", 1)[0]
    if root:
        allowed.add(root)


def _camel(name: str) -> str:
    """Return the lowerCamelCase form of a snake_case capability name."""

    parts = name.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _type_matches(value: Any, type_name: str) -> bool:
    """Return whether a value matches a declared registry parameter type."""

    if type_name == "string":
        return isinstance(value, str)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    return True


def _coercible_choice(
    parameter: dict[str, Any], value: Any, type_name: str
) -> bool:
    """Accept JSON scalars that stringify to a declared choice value.

    Registry schemas frequently model numeric choices as strings because the
    vendor CLI consumes them as strings, while RightHand forwards JSON numbers.
    """

    choices = parameter.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    allowed = {_stringify(item) for item in choices}
    if type_name == "string" and isinstance(value, (int, float)) and not isinstance(
        value, bool
    ):
        return _stringify(value) in allowed
    if type_name == "boolean" and isinstance(value, str):
        return value.strip().casefold() in {"true", "false"} and (
            value.strip().casefold() in allowed
        )
    if type_name == "integer" and isinstance(value, str):
        text = value.strip()
        return text.isdigit() and text in allowed
    if type_name == "number" and isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return False
        return _stringify(number) in allowed
    return False


def _actual_type_name(value: Any) -> str:
    """Return a readable registry-style type name for a value."""

    for candidate, label in _TYPE_NAMES:
        if isinstance(value, candidate):
            return label
    return type(value).__name__


def _is_empty(value: Any) -> bool:
    """Return whether a value counts as not supplied."""

    if value is None:
        return True
    if isinstance(value, (str, list, dict)):
        return len(value) == 0
    return False


def _is_present(value: Any) -> bool:
    """Return whether a value counts as explicitly supplied."""

    return not _is_empty(value)


def _as_number(value: Any) -> float | None:
    """Return a numeric view of a scalar, excluding booleans."""

    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _stringify(value: Any) -> str:
    """Normalize a scalar for choice comparison."""

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _display(value: Any) -> str:
    """Render a scalar for a short human-readable validation message."""

    if isinstance(value, str):
        return repr(value)
    if isinstance(value, bool):
        return _stringify(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _choices_display(choices: list[Any]) -> str:
    """Render an allowed-value list in the message format used by the API."""

    return "[" + ", ".join(_display(item) for item in choices) + "]"


__all__ = ["CapabilityParameterError", "validate_capability_parameters"]
