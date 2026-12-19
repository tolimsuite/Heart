from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.domain.models.model_registry import ModelRegistry

REGISTRY_GLOB = "registry*.json"


def _object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    return {}


_SCENES = {
    "textOnly": "text",
    "textToImage": "text_to_image",
    "imageToImage": "image_to_image",
    "imageEdit": "image_edit",
    "imageUpscale": "image_upscale",
    "textToVideo": "text_to_video",
    "imageToVideo": "image_to_video",
    "startEndToVideo": "start_end_to_video",
    "referenceToVideo": "reference_to_video",
    "videoToVideo": "video_to_video",
}
_KLING = {
    "omni_t2v": "text_to_video",
    "omni_i2v": "image_to_video",
    "standard_i2v": "image_to_video",
    "turbo_i2v": "image_to_video",
    "omni_first_last": "start_end_to_video",
    "omni_reference": "reference_to_video",
    "standard_multi": "reference_to_video",
    "omni_feature_video": "feature_video",
    "omni_edit": "video_edit",
}
_VIDEO_SCENARIOS = {
    "text_to_video": "text_to_video",
    "first_frame": "image_to_video",
    "last_frame": "last_frame_to_video",
    "first_last_frame": "start_end_to_video",
    "multimodal_reference": "reference_to_video",
    "video_edit": "video_edit",
    "video_extend": "video_extend",
}
_LABELS = {
    "text": "文本生成",
    "text_to_image": "文生图",
    "image_to_image": "图生图",
    "image_edit": "图片编辑",
    "image_upscale": "图片高清",
    "text_to_video": "文生视频",
    "image_to_video": "首帧图生视频",
    "last_frame_to_video": "尾帧图生视频",
    "start_end_to_video": "首尾帧视频",
    "reference_to_video": "多参考视频",
    "feature_video": "视频特征参考",
    "video_edit": "视频编辑",
    "lip_sync": "对口型",
    "audio": "语音合成",
    "voice_clone": "音色克隆",
}
_PRESENTATION_FIELDS = (
    "imageRefine",
    "supportsTextInput",
    "supportsSystemPrompt",
    "supportsImageInput",
    "supportsMultiImageInput",
    "maxOutputCount",
    "defaultOutputCount",
    "supportsAspectRatio",
    "supportsSizePreset",
    "supportsDuration",
    "supportsFirstFrame",
    "supportsLastFrame",
    "defaultSizeCode",
    "defaultAspectRatio",
    "defaultDurationSeconds",
)
_VIDEO_CODES = {
    "text_to_video",
    "image_to_video",
    "last_frame_to_video",
    "start_end_to_video",
    "reference_to_video",
    "video_to_video",
    "feature_video",
    "video_edit",
    "video_extend",
}


def _legacy_code(model: dict[str, Any], capability: dict[str, Any] | None = None) -> str:
    capability = capability if capability is not None else _object(model.get("capability_json"))
    if capability.get("lipSync") is True:
        return "lip_sync"
    selected = _KLING.get(str(capability.get("klingScenario") or "")) or _VIDEO_SCENARIOS.get(
        str(capability.get("videoScenario") or "")
    )
    if selected:
        return selected
    raw = str(model.get("generate_mode") or model.get("model_type") or "text").strip().lower()
    return re.sub(r"[^a-z0-9_]+", "_", raw.replace("-", "_")) or "text"


def _number(value: Any) -> Any:
    if hasattr(value, "to_integral_value"):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _legacy_parameters(model: dict[str, Any], capability: dict[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    options: list[dict[str, Any]] = []
    model_type = str(model.get("model_type") or "").lower()

    def field(name: str, label: str, kind: str) -> dict[str, Any]:
        value: dict[str, Any] = {"name": name, "label": label, "type": kind}
        if name in {"prompt", "ttsText"}:
            value["widget"] = "textarea"
        return value

    def add_choice(
        destination: list[dict[str, Any]],
        name: str,
        label: str,
        kind: str,
        choices_key: str,
        default_key: str,
        fallback_default: Any,
    ) -> None:
        choices = capability.get(choices_key)
        if not isinstance(choices, list) or not choices:
            return
        if kind == "integer":
            if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in choices):
                return
        elif any(not isinstance(item, str) for item in choices):
            return
        parameter = field(name, label, kind)
        parameter["choices"] = copy.deepcopy(choices)
        default = capability.get(default_key, fallback_default)
        if default is not None:
            parameter["defaultValue"] = _number(default)
        if name == "durationSeconds":
            parameter["unit"] = "秒"
        destination.append(parameter)

    fields.append(field("ttsText" if model_type == "audio" else "prompt", "合成文本" if model_type == "audio" else "提示词", "string"))
    if model_type == "image":
        add_choice(fields, "size", "输出规格", "string", "sizeOptions", "defaultSize", model.get("default_size_code"))
        if capability.get("allowCustomWH") is True:
            for parameter in fields:
                if parameter["name"] == "size":
                    parameter.pop("choices", None)
        add_choice(options, "aspectRatio", "画面比例", "string", "aspectRatioOptions", "defaultAspectRatio", model.get("default_aspect_ratio"))
        maximum = _number(model.get("max_output_count"))
        if isinstance(maximum, (int, float)) and maximum > 0:
            count = field("expectedImageCount", "生成张数", "integer")
            count["minimum"] = 1
            count["maximum"] = maximum
            if model.get("default_output_count") is not None:
                count["defaultValue"] = _number(model.get("default_output_count"))
            fields.append(count)
    elif model_type == "video":
        add_choice(fields, "durationSeconds", "视频时长", "integer", "durationOptions", "defaultDurationSeconds", model.get("default_duration_seconds"))
        add_choice(fields, "aspectRatio", "画面比例", "string", "aspectRatioOptions", "defaultAspectRatio", model.get("default_aspect_ratio"))
        add_choice(options, "resolution", "输出规格", "string", "sizeOptions", "defaultSize", model.get("default_size_code"))
        for parameter in options:
            parameter.pop("defaultValue", None)
        if capability.get("supportsAudio") is True:
            fields.append(field("audio", "生成音频", "boolean"))
        if capability.get("supportsBgm") is True:
            fields.append(field("bgm", "背景音乐", "boolean"))
    if options:
        group = field("options", "生成参数", "object")
        group["properties"] = options
        group["defaultValue"] = {}
        fields.append(group)
    return fields


def _legacy_presentation(model: dict[str, Any], capability: dict[str, Any], code: str) -> dict[str, Any]:
    presentation: dict[str, Any] = {}
    for source, target in (
        ("supports_text_input", "supportsTextInput"),
        ("supports_system_prompt", "supportsSystemPrompt"),
        ("supports_image_input", "supportsImageInput"),
        ("supports_multi_image_input", "supportsMultiImageInput"),
        ("max_output_count", "maxOutputCount"),
        ("default_output_count", "defaultOutputCount"),
        ("supports_aspect_ratio", "supportsAspectRatio"),
        ("supports_size_preset", "supportsSizePreset"),
        ("supports_duration", "supportsDuration"),
        ("supports_first_frame", "supportsFirstFrame"),
        ("supports_last_frame", "supportsLastFrame"),
        ("default_size_code", "defaultSizeCode"),
        ("default_aspect_ratio", "defaultAspectRatio"),
        ("default_duration_seconds", "defaultDurationSeconds"),
    ):
        if model.get(source) is not None:
            presentation[target] = _number(model[source])
    if "defaultSize" in capability:
        presentation["defaultSizeCode"] = capability["defaultSize"]
    for key in _PRESENTATION_FIELDS:
        if key in capability:
            presentation[key] = capability[key]
    if code in _VIDEO_CODES:
        declared: set[str] = set()
        for field in ("requiredInputs", "allowedInputs"):
            value = capability.get(field)
            if isinstance(value, list):
                declared.update(str(item) for item in value)
        presentation["supportsFirstFrame"] = (
            "firstFrame" in declared or code in {"image_to_video", "start_end_to_video"}
        )
        presentation["supportsLastFrame"] = (
            "lastFrame" in declared or code in {"last_frame_to_video", "start_end_to_video"}
        )
    return presentation


def _legacy_build_definition(
    model: dict[str, Any], code: str, capability: dict[str, Any]
) -> dict[str, Any]:
    presentation = _legacy_presentation(model, capability, code)
    binding: dict[str, Any] = {
        "code": f"route_{model['id']}",
        "protocol": model.get("protocol") or "",
        "upstreamModel": model.get("real_model_code") or model.get("model_code") or "",
        "apiSuffix": model.get("api_suffix") or "",
        "apiVersion": model.get("api_version") or "",
        "defaultBinding": True,
        "enabled": True,
        "capability": capability,
        "presentation": presentation,
        "fixedParameters": _object(model.get("extra_body")),
        "parameterMapping": _object(model.get("param_mapping_json")),
        "mappings": [],
    }
    for source, target in (
        ("billing_mode", "billingMode"),
        ("billing_rule_json", "billingRule"),
        ("cost_credits", "costCredits"),
    ):
        value = model.get(source)
        if value is None:
            continue
        binding[target] = _object(value) if target == "billingRule" else _number(value)
    return {
        "code": code,
        "label": _LABELS.get(code, code),
        "generateMode": code,
        "enabled": True,
        "defaultCapability": False,
        "evidenceStatus": "LEGACY_MIGRATED",
        "sourceUrls": [],
        "parameters": _legacy_parameters(model, capability),
        "rules": [],
        "presentation": presentation,
        "bindings": [binding],
    }


def _legacy_definitions(model: dict[str, Any]) -> list[dict[str, Any]]:
    capability = _object(model.get("capability_json"))
    if capability.get("lipSync") is True:
        definition = _legacy_build_definition(model, "lip_sync", capability)
        definition["defaultCapability"] = True
        return [definition]
    selected = _KLING.get(str(capability.get("klingScenario") or "")) or _VIDEO_SCENARIOS.get(
        str(capability.get("videoScenario") or "")
    )
    result: list[dict[str, Any]] = []
    if selected:
        scenes = capability.get("sceneRules")
        if isinstance(scenes, dict) and len(scenes) == 1:
            scene = next(iter(scenes.values()))
            if isinstance(scene, dict):
                capability.update(scene)
        result.append(_legacy_build_definition(model, selected, capability))
    else:
        scenes = capability.get("sceneRules")
        if isinstance(scenes, dict):
            for scene, scene_capability in scenes.items():
                if scene not in _SCENES:
                    continue
                scoped = copy.deepcopy(capability)
                scoped["sceneRules"] = {scene: copy.deepcopy(scene_capability)}
                if isinstance(scene_capability, dict):
                    scoped.update(scene_capability)
                result.append(_legacy_build_definition(model, _SCENES[scene], scoped))
        if not result:
            result.append(_legacy_build_definition(model, _legacy_code(model, capability), capability))
    primary = _legacy_code(model, capability)
    if (
        (
            capability.get("klingScenario") == "standard_multi"
            or selected is None
            and any(item["code"] == "image_to_video" for item in result)
        )
        and model.get("supports_first_frame") is True
        and model.get("supports_last_frame") is True
        and all(item["code"] != "start_end_to_video" for item in result)
    ):
        result.append(_legacy_build_definition(model, "start_end_to_video", capability))
    preferred = next((item for item in result if item["code"] == primary), result[0])
    preferred["defaultCapability"] = True
    return result


def build_definitions(
    model: dict[str, Any],
    capability_rows: list[dict[str, Any]],
    binding_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not capability_rows:
        return _legacy_definitions(model)
    bindings_by_capability: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in sorted(binding_rows, key=lambda item: (item.get("sort_order", 0), item.get("id", 0))):
        bindings_by_capability[str(row.get("capability_code") or "")].append(
            _object(row.get("definition_json"))
        )
    result: list[dict[str, Any]] = []
    for row in sorted(capability_rows, key=lambda item: (item.get("sort_order", 0), item.get("id", 0))):
        definition = _object(row.get("definition_json"))
        code = str(row.get("capability_code") or definition.get("code") or "")
        if not code:
            raise ValueError(f"model {model.get('id')} has capability without a code")
        definition["code"] = code
        definition.setdefault("generateMode", row.get("generate_mode") or code)
        definition["bindings"] = bindings_by_capability.get(code, [])
        if not definition["bindings"]:
            raise ValueError(f"model {model.get('id')} capability {code} has no protocol binding")
        result.append(definition)
    return result


def _route_entry(
    model: dict[str, Any], provider_code: str, definitions: list[dict[str, Any]]
) -> dict[str, Any]:
    route_key = str(model.get("heart_route_key") or "").strip()
    if not route_key:
        raise ValueError(f"model {model.get('id')} has no heart_route_key")
    entry: dict[str, Any] = {
        "provider": provider_code.strip().lower(),
        "model_name": str(model.get("real_model_code") or model.get("model_code") or route_key),
        "route_key": route_key,
        "modality": str(model.get("model_type") or "text").strip().lower(),
        "task": str(model.get("generate_mode") or "chat"),
        "status": "active" if str(model.get("status")) == "0" else "disabled",
        "priority": int(model.get("priority") or 0),
        "capability_definitions": definitions,
    }
    return entry


def _merge_registry(
    path: Path,
    entries: list[dict[str, Any]],
    provider: str,
    *,
    replace_definitions: bool = False,
) -> tuple[dict[str, Any], dict[str, int]]:
    if path.exists():
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
            raise ValueError(f"invalid model registry file: {path}")
    else:
        payload = {"version": "v1", "provider": provider.strip().lower(), "models": []}
    existing = {str(item.get("route_key") or ""): item for item in payload.get("models", [])}
    stats = {"added": 0, "updated": 0, "unchanged": 0}
    for entry in entries:
        route_key = entry["route_key"]
        if route_key not in existing:
            payload.setdefault("models", []).append(copy.deepcopy(entry))
            existing[route_key] = entry
            stats["added"] += 1
            continue
        current = existing[route_key]
        previous = current.get("capability_definitions") or []
        incoming = entry.get("capability_definitions") or []
        if previous == incoming:
            stats["unchanged"] += 1
            continue
        if previous and not replace_definitions:
            raise ValueError(
                f"route {route_key} already has capability_definitions; pass --replace-definitions to overwrite"
            )
        current["capability_definitions"] = incoming
        stats["updated"] += 1
    ModelRegistry.model_validate(payload)
    return payload, stats


def _load_postgres(dsn: str) -> list[dict[str, Any]]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise SystemExit("psycopg is required; install Heart with pip install -e '.[v2_3]'") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT m.*, p.provider_code AS __provider_code
                FROM right_hand_ai_model m
                JOIN right_hand_ai_provider p ON p.id = m.provider_id
                WHERE m.del_flag = '0'
                  AND m.heart_route_key IS NOT NULL
                  AND btrim(m.heart_route_key) <> ''
                ORDER BY m.id
                """
            )
            models = list(cursor.fetchall())
            if not models:
                return []
            ids = [model["id"] for model in models]
            cursor.execute(
                "SELECT * FROM right_hand_ai_model_capability WHERE model_id = ANY(%s) ORDER BY model_id, sort_order, id",
                (ids,),
            )
            capabilities: dict[Any, list[dict[str, Any]]] = defaultdict(list)
            for row in cursor.fetchall():
                capabilities[row["model_id"]].append(row)
            cursor.execute(
                "SELECT * FROM right_hand_ai_model_protocol_binding WHERE model_id = ANY(%s) ORDER BY model_id, sort_order, id",
                (ids,),
            )
            bindings: dict[Any, list[dict[str, Any]]] = defaultdict(list)
            for row in cursor.fetchall():
                bindings[row["model_id"]].append(row)
    return [
        {
            "model": model,
            "capabilities": capabilities.get(model["id"], []),
            "bindings": bindings.get(model["id"], []),
        }
        for model in models
    ]


def _input_snapshot(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("input snapshot must be a list or an object with a models list")
    return rows


def write_snapshot(
    snapshot: list[dict[str, Any]],
    models_dir: Path,
    *,
    replace_definitions: bool = False,
    apply: bool = True,
) -> dict[str, Any]:
    existing_by_route: dict[str, tuple[Path, dict[str, Any]]] = {}
    for path in sorted(models_dir.glob(REGISTRY_GLOB)):
        payload = json.loads(path.read_text(encoding="utf-8"))
        for item in payload.get("models", []):
            key = str(item.get("route_key") or "")
            if key:
                existing_by_route[key] = (path, payload)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    routes_seen: dict[str, str] = {}
    skipped: list[str] = []
    for item in snapshot:
        model = item.get("model", item)
        route_key = str(model.get("heart_route_key") or "").strip()
        if not route_key:
            skipped.append(f"model {model.get('id')}: missing heart_route_key")
            continue
        provider_code = str(
            model.get("__provider_code")
            or model.get("provider_code")
            or item.get("provider_code")
            or model.get("provider")
            or ""
        ).strip().lower()
        if not provider_code:
            raise ValueError(f"model {model.get('id')} has no provider code")
        definitions = build_definitions(model, item.get("capabilities") or [], item.get("bindings") or [])
        entry = _route_entry(model, provider_code, definitions)
        if route_key in routes_seen:
            raise ValueError(f"duplicate heart_route_key in input: {route_key}")
        routes_seen[route_key] = route_key
        target = existing_by_route.get(route_key)
        target_path = target[0] if target else models_dir / f"registry.{re.sub(r'[^a-z0-9_-]+', '_', provider_code)}.json"
        grouped[str(target_path)].append(entry)
    results: dict[str, Any] = {}
    pending_writes: list[tuple[Path, dict[str, Any]]] = []
    for path_text, entries in grouped.items():
        path = Path(path_text)
        provider_code = json.loads(path.read_text(encoding="utf-8")).get("provider") if path.exists() else entries[0]["provider"]
        provider_code = provider_code or entries[0]["provider"]
        merged_payload, stats = _merge_registry(
            path, entries, provider_code, replace_definitions=replace_definitions
        )
        pending_writes.append((path, merged_payload))
        results[str(path)] = stats
    if apply:
        serialized: list[tuple[Path, str]] = []
        for path, merged_payload in pending_writes:
            serialized.append((path, json.dumps(merged_payload, ensure_ascii=False, indent=2) + "\n"))
        for path, content in serialized:
            temporary = path.with_name(f".{path.name}.tmp")
            try:
                temporary.write_text(content, encoding="utf-8")
                os.replace(temporary, path)
            finally:
                if temporary.exists():
                    temporary.unlink()
    return {"files": results, "skipped": skipped, "routes": len(routes_seen), "applied": apply}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate RightHand capability definitions into Heart model registry files."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dsn", help="RightHand PostgreSQL DSN")
    source.add_argument("--input", type=Path, help="Pre-exported JSON snapshot")
    parser.add_argument("--models-dir", type=Path, default=ROOT / "configs" / "models")
    parser.add_argument("--replace-definitions", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    snapshot = _input_snapshot(args.input) if args.input else _load_postgres(args.dsn)
    result = write_snapshot(
        snapshot,
        args.models_dir,
        replace_definitions=args.replace_definitions,
        apply=not args.dry_run,
    )
    result["dry_run"] = args.dry_run
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
