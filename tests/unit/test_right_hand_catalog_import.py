from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "right_hand_catalog_import", ROOT / "scripts" / "migrate_right_hand_model_catalog.py"
)
assert spec and spec.loader
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def _model(**overrides):
    row = {
        "id": 11,
        "provider_id": 3,
        "__provider_code": "seedance",
        "model_code": "seedance-local",
        "real_model_code": "seedance-1-0-pro",
        "model_type": "video",
        "generate_mode": "text_to_video",
        "protocol": "seedance:video",
        "api_suffix": "/v1/video",
        "api_version": "v1",
        "capability_json": '{"durationOptions":[5,10],"supportsImageInput":true}',
        "param_mapping_json": '{"duration":"duration_seconds"}',
        "extra_body": '{"watermark":false}',
        "heart_route_key": "right-hand.video.seedance-pro",
        "status": "0",
        "del_flag": "0",
        "priority": 80,
        "supports_image_input": True,
        "billing_mode": "SKU",
        "billing_rule_json": '{"meterType":"PER_SECOND"}',
        "cost_credits": 12.5,
    }
    row.update(overrides)
    return row


def test_legacy_capability_is_converted_into_a_complete_definition():
    definition = migration.build_definitions(_model(), [], [])[0]

    assert definition["code"] == "text_to_video"
    assert definition["defaultCapability"] is True
    binding = definition["bindings"][0]
    assert binding["protocol"] == "seedance:video"
    assert binding["apiSuffix"] == "/v1/video"
    assert binding["capability"]["durationOptions"] == [5, 10]
    assert binding["parameterMapping"] == {"duration": "duration_seconds"}
    assert binding["fixedParameters"] == {"watermark": False}
    assert binding["billingMode"] == "SKU"
    assert definition["presentation"]["supportsImageInput"] is True


def test_structured_capability_rows_keep_bindings_and_billing_metadata():
    capability_rows = [
        {
            "id": 2,
            "model_id": 11,
            "capability_code": "image_to_video",
            "generate_mode": "image_to_video",
            "sort_order": 1,
            "definition_json": json.dumps(
                {"code": "image_to_video", "label": "首帧图生视频", "enabled": True, "parameters": [{"name": "prompt"}]},
                ensure_ascii=False,
            ),
        },
        {
            "id": 1,
            "model_id": 11,
            "capability_code": "text_to_video",
            "generate_mode": "text_to_video",
            "sort_order": 0,
            "definition_json": json.dumps(
                {"code": "text_to_video", "label": "文生视频", "enabled": True, "defaultCapability": True}
            ),
        },
    ]
    binding_rows = [
        {
            "id": 1,
            "model_id": 11,
            "capability_code": "text_to_video",
            "sort_order": 0,
            "definition_json": json.dumps(
                {
                    "code": "route_11",
                    "protocol": "seedance:video",
                    "defaultBinding": True,
                    "enabled": True,
                    "capability": {"durationOptions": [5, 10]},
                    "billingMode": "SKU",
                    "billingRule": {"meterType": "PER_SECOND"},
                }
            ),
        },
        {
            "id": 2,
            "model_id": 11,
            "capability_code": "image_to_video",
            "sort_order": 0,
            "definition_json": json.dumps(
                {"code": "route_i2v", "protocol": "seedance:video", "enabled": True,"capability":{}}
            ),
        },
    ]

    definitions = migration.build_definitions(_model(), capability_rows, binding_rows)

    assert [definition["code"] for definition in definitions] == ["text_to_video", "image_to_video"]
    assert definitions[0]["bindings"][0]["billingMode"] == "SKU"
    assert definitions[0]["bindings"][0]["capability"]["durationOptions"] == [5, 10]
    assert definitions[1]["bindings"][0]["code"] == "route_i2v"


def test_merge_adds_definitions_without_overwriting_existing_entries(tmp_path):
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    existing = {
        "version": "v1",
        "provider": "seedance",
        "models": [
            {
                "provider": "seedance",
                "model_name": "seedance-1-0-pro",
                "route_key": "right-hand.video.seedance-pro",
                "priority": 90,
                "upstream": {"base_url_env": "SEEDANCE_BASE_URL", "api_key_env": "SEEDANCE_API_KEY"},
            }
        ],
    }
    (models_dir / "registry.seedance.json").write_text(json.dumps(existing), encoding="utf-8")

    result = migration.write_snapshot(
        [{"model": _model(), "capabilities": [], "bindings": []}], models_dir
    )

    assert result["routes"] == 1
    payload = json.loads((models_dir / "registry.seedance.json").read_text(encoding="utf-8"))
    assert len(payload["models"]) == 1
    entry = payload["models"][0]
    assert entry["priority"] == 90
    assert entry["upstream"]["base_url_env"] == "SEEDANCE_BASE_URL"
    assert entry["capability_definitions"][0]["code"] == "text_to_video"
    assert result["files"][str(models_dir / "registry.seedance.json")]["updated"] == 1


def test_merge_refuses_to_overwrite_existing_definitions_by_default(tmp_path):
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    existing = {
        "version": "v1",
        "provider": "seedance",
        "models": [
            {
                "provider": "seedance",
                "model_name": "seedance-1-0-pro",
                "route_key": "right-hand.video.seedance-pro",
                "capability_definitions": [{"code": "curated", "label": "Curated", "generateMode": "text_to_video"}],
            }
        ],
    }
    (models_dir / "registry.seedance.json").write_text(json.dumps(existing), encoding="utf-8")

    with pytest.raises(ValueError, match="replace-definitions"):
        migration.write_snapshot(
            [{"model": _model(), "capabilities": [], "bindings": []}], models_dir
        )

    result = migration.write_snapshot(
        [{"model": _model(), "capabilities": [], "bindings": []}],
        models_dir,
        replace_definitions=True,
    )
    assert result["files"][str(models_dir / "registry.seedance.json")]["updated"] == 1


def test_new_provider_gets_a_valid_registry_file(tmp_path):
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    model = _model(__provider_code="My Provider", heart_route_key="right-hand.video.custom")

    result = migration.write_snapshot(
        [{"model": model, "capabilities": [], "bindings": []}], models_dir
    )

    path = models_dir / "registry.my_provider.json"
    assert path.exists()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["models"][0]["route_key"] == "right-hand.video.custom"
    assert payload["models"][0]["capability_definitions"]
    assert list(result["files"]) == [str(path)]


def test_legacy_multi_scene_definitions_keep_parameters_and_presentation():
    capability = {
        "sceneRules": {
            "textToVideo": {"requiredInputs": ["text"]},
            "imageToVideo": {"requiredInputs": ["text", "image"]},
        },
        "durationOptions": [5, 10],
        "defaultDurationSeconds": 5,
        "aspectRatioOptions": ["16:9", "9:16"],
        "defaultAspectRatio": "16:9",
        "sizeOptions": ["720p", "1080p"],
        "defaultSize": "720p",
        "supportsAudio": True,
        "maxReferenceImages": 2,
    }
    model = _model(
        capability_json=json.dumps(capability),
        generate_mode="text_to_video",
        supports_first_frame=True,
        supports_last_frame=True,
    )

    definitions = migration.build_definitions(model, [], [])

    assert [item["code"] for item in definitions] == [
        "text_to_video",
        "image_to_video",
        "start_end_to_video",
    ]
    assert definitions[0]["defaultCapability"] is True
    assert definitions[1]["defaultCapability"] is False
    text_definition = definitions[0]
    duration = next(field for field in text_definition["parameters"] if field["name"] == "durationSeconds")
    assert duration["choices"] == [5, 10]
    assert duration["defaultValue"] == 5
    assert duration["unit"] == "秒"
    options = next(field for field in text_definition["parameters"] if field["name"] == "options")
    assert {field["name"] for field in options["properties"]} == {"resolution"}
    assert any(field["name"] == "aspectRatio" for field in text_definition["parameters"])
    assert any(field["name"] == "audio" for field in text_definition["parameters"])
    assert definitions[1]["presentation"]["supportsFirstFrame"] is True
    assert definitions[2]["presentation"]["supportsLastFrame"] is True


def test_decimal_database_values_are_serializable_and_dry_run_does_not_write(tmp_path):
    from decimal import Decimal

    models_dir = tmp_path / "models"
    models_dir.mkdir()
    model = _model(cost_credits=Decimal("1.25"))
    snapshot = [{"model": model, "capabilities": [], "bindings": []}]

    dry_run = migration.write_snapshot(snapshot, models_dir, apply=False)

    assert dry_run["applied"] is False
    assert list(models_dir.iterdir()) == []
    result = migration.write_snapshot(snapshot, models_dir)
    assert result["applied"] is True
    path = models_dir / "registry.seedance.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["models"][0]["capability_definitions"][0]["bindings"][0]["costCredits"] == 1.25


def test_multiple_providers_targeting_one_existing_file_are_merged_together(tmp_path):
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    payload = {
        "version": "v1",
        "provider": "seedance",
        "models": [
            {
                "provider": "seedance",
                "model_name": "a",
                "route_key": "right-hand.video.a",
                "priority": 1,
            },
            {
                "provider": "seedance",
                "model_name": "b",
                "route_key": "right-hand.video.b",
                "priority": 2,
            },
        ],
    }
    (models_dir / "registry.seedance.json").write_text(json.dumps(payload), encoding="utf-8")
    snapshot = [
        {"model": _model(id=1, heart_route_key="right-hand.video.a"), "capabilities": [], "bindings": []},
        {"model": _model(id=2, heart_route_key="right-hand.video.b", generate_mode="image_to_video"), "capabilities": [], "bindings": []},
    ]

    migration.write_snapshot(snapshot, models_dir)

    updated = json.loads((models_dir / "registry.seedance.json").read_text(encoding="utf-8"))
    assert len(updated["models"]) == 2
    assert all(item.get("capability_definitions") for item in updated["models"])
