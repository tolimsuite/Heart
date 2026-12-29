from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.core.config.settings import Settings
from app.domain.models.model_registry import ModelRegistry
from app.infrastructure.providers.model_registry import resolve_model_registry_paths
from scripts.validate_model_registry import main, validate_registry

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "configs" / "models" / "templates" / "registry.tokenhub.custom-model.template.json"
ENDPOINT = "https://tokenhub.tencentmaas.com/v1/chat/completions"


def _payload(model_name: str = "custom-model-example") -> dict[str, Any]:
    return {
        "version": "v1",
        "provider": "tencent",
        "vendor": "qwen",
        "whitelist": True,
        "whitelist_model_ids": [model_name],
        "models": [
            {
                "provider": "tencent",
                "vendor": "qwen",
                "model_name": model_name,
                "route_key": f"tencent:{model_name}",
                "modality": "video",
                "task": "video_generation",
                "availability": "on_demand",
                "status": "active",
                "priority": 0,
                "harness_product": "tokenhub.video",
                "price": {
                    "currency": "CNY",
                    "unit": "million tokens",
                    "input": 0.5,
                    "output": 1.0,
                    "source": "tokenhub_endpoint_get.TokenPricing",
                    "charging": [
                        {
                            "type": "Uniform",
                            "charge_unit": "TOKEN",
                            "items": [
                                {"condition": "Input", "price": "0.5"},
                                {"condition": "Output", "price": "1.0"},
                            ],
                        }
                    ],
                },
                "rate_limit": {
                    "requests_per_minute": 100000,
                    "queries_per_minute": 100000,
                    "source": "tokenhub_endpoint_get",
                },
                "region": "cn-guangzhou",
                "version": "v1",
                "whitelist": True,
                "tokenhub_status": "online",
                "tokenhub_whitelist_group": "example-group",
                "tokenhub_whitelist": {
                    "EndpointId": model_name,
                    "ModelId": model_name,
                    "ApiEndpoint": ENDPOINT,
                    "ServiceType": "VISION",
                    "ChargeType": "TOKEN",
                    "TokenPricing": {"InputPrice": "0.5", "OutputPrice": "1.0"},
                    "RPM": 100000,
                    "QPM": 100000,
                },
                "sourceUrls": [],
                "capability_definitions": [
                    {
                        "code": "video_generation",
                        "label": "Video generation",
                        "generateMode": "text_to_video",
                        "enabled": True,
                        "defaultCapability": True,
                        "evidenceStatus": "DECLARED",
                        "sourceUrls": [],
                        "parameters": [
                            {
                                "name": "prompt",
                                "label": "Prompt",
                                "type": "string",
                                "required": True,
                                "widget": "textarea",
                            },
                            {
                                "name": "duration",
                                "label": "Duration",
                                "type": "integer",
                                "required": False,
                                "defaultValue": 5,
                                "minimum": 1,
                                "maximum": 30,
                                "unit": "second",
                            },
                            {
                                "name": "resolution",
                                "label": "Resolution",
                                "type": "string",
                                "required": False,
                                "choices": ["480p", "720p"],
                                "defaultValue": "480p",
                            },
                            {
                                "name": "generate_audio",
                                "label": "Generate audio",
                                "type": "boolean",
                                "required": False,
                                "defaultValue": True,
                            },
                        ],
                        "rules": [],
                        "presentation": {},
                        "bindings": [
                            {
                                "code": "default",
                                "protocol": "openai-compatible-text",
                                "upstreamModel": model_name,
                                "apiSuffix": "/chat/completions",
                                "apiVersion": "v1",
                                "defaultBinding": True,
                                "enabled": True,
                                "capability": {
                                    "tokenhubWhitelist": True,
                                    "kind": "vision-video",
                                    "sync": True,
                                    "apiEndpoint": ENDPOINT,
                                },
                                "taskQuerySuffix": "",
                                "presentation": {},
                                "fixedParameters": {},
                                "parameterMapping": {},
                                "mappings": [],
                            }
                        ],
                    }
                ],
            }
        ],
    }


def _write_harness(root: Path) -> None:
    path = root / "configs" / "harness" / "harness.tokenhub.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"vendor": "tencent", "profiles": [{"product": "tokenhub.video"}]}, indent=2),
        encoding="utf-8",
    )


def _write_registry(
    root: Path, payload: dict[str, Any], name: str = "registry.tokenhub.custom-model.json"
) -> Path:
    path = root / "configs" / "models" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _make_root(tmp_path: Path, payload: dict[str, Any] | None = None) -> Path:
    _write_harness(tmp_path)
    _write_registry(tmp_path, payload if payload is not None else _payload())
    return tmp_path


def _rules(report: Any, severity: str = "FAIL") -> set[str]:
    return {finding.rule for finding in report.findings if finding.severity == severity}


def test_existing_registry_configs_validate_with_zero_errors() -> None:
    report = validate_registry(ROOT)
    assert report.ok is True
    assert report.errors == []
    assert len(report.registry_files) == 23
    assert report.models_checked == 176
    assert all(path.startswith("configs/models/") for path in report.registry_files)
    assert any(f.rule == "C-06" and f.model == "custom-model-wan-v3.0" for f in report.warnings)
    assert any(f.rule == "F-05" and f.model == "custom-model-happywan" for f in report.warnings)
    assert any(f.rule == "H-02" and f.model == "custom-model-happywan-prime" for f in report.warnings)
    assert {f.model for f in report.warnings if f.rule == "H-02"} == {
        "custom-model-happywan",
        "custom-model-happywan-prime",
        "custom-model-wan-v3.0",
        "custom-model-wan-v3.0-prime",
    }


def test_template_is_not_loaded_by_registry_glob_and_covers_required_fields(
    tmp_path: Path,
) -> None:
    assert TEMPLATE.is_file()
    assert (TEMPLATE.parent / "README.md").is_file()
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    paths = resolve_model_registry_paths(settings)
    assert len(paths) == 23
    assert TEMPLATE not in paths
    assert all(path.parent == ROOT / "configs" / "models" for path in paths)
    assert paths == sorted(
        path for path in (ROOT / "configs" / "models").glob("registry*.json") if path.is_file()
    )
    registry = ModelRegistry.model_validate(template)
    assert len(registry.models) == 1
    assert {"version", "provider", "vendor", "whitelist", "whitelist_model_ids"} <= set(template)
    model = template["models"][0]
    assert {
        "provider",
        "vendor",
        "model_name",
        "route_key",
        "modality",
        "task",
        "availability",
        "status",
        "priority",
        "harness_product",
        "price",
        "rate_limit",
        "region",
        "version",
        "whitelist",
        "tokenhub_status",
        "tokenhub_whitelist_group",
        "tokenhub_whitelist",
        "sourceUrls",
        "capability_definitions",
    } <= set(model)
    capability = model["capability_definitions"][0]
    assert {
        "code",
        "label",
        "generateMode",
        "enabled",
        "defaultCapability",
        "evidenceStatus",
        "sourceUrls",
        "parameters",
        "rules",
        "presentation",
        "bindings",
    } <= set(capability)
    parameter_keys: set[str] = set()
    for parameter in capability["parameters"]:
        assert {"name", "label", "type", "required"} <= set(parameter)
        parameter_keys |= set(parameter)
    assert {
        "widget",
        "choices",
        "defaultValue",
        "minimum",
        "maximum",
        "unit",
    } <= parameter_keys
    binding = capability["bindings"][0]
    assert {
        "code",
        "protocol",
        "upstreamModel",
        "apiSuffix",
        "apiVersion",
        "defaultBinding",
        "enabled",
        "capability",
        "taskQuerySuffix",
        "presentation",
        "fixedParameters",
        "parameterMapping",
        "mappings",
    } <= set(binding)


def test_duplicate_route_key_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    second = copy.deepcopy(payload["models"][0])
    second["model_name"] = "custom-model-example-two"
    second["whitelist"] = False
    payload["models"].append(second)
    report = validate_registry(_make_root(tmp_path, payload))
    assert report.ok is False
    assert any(
        finding.rule == "A-04" and finding.severity == "FAIL" for finding in report.findings
    )


def test_missing_default_capability_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    payload["models"][0]["capability_definitions"][0]["defaultCapability"] = False
    report = validate_registry(_make_root(tmp_path, payload))
    assert "C-02" in _rules(report)


def test_default_value_outside_choices_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    parameters = payload["models"][0]["capability_definitions"][0]["parameters"]
    resolution = next(item for item in parameters if item["name"] == "resolution")
    resolution["defaultValue"] = "1440p"
    report = validate_registry(_make_root(tmp_path, payload))
    assert "E-04" in _rules(report)


def test_minimum_greater_than_maximum_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    parameters = payload["models"][0]["capability_definitions"][0]["parameters"]
    duration = next(item for item in parameters if item["name"] == "duration")
    duration["minimum"] = 40
    duration["maximum"] = 30
    report = validate_registry(_make_root(tmp_path, payload))
    assert "E-05" in _rules(report)


def test_unknown_harness_product_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    payload["models"][0]["harness_product"] = "tokenhub.unknown"
    report = validate_registry(_make_root(tmp_path, payload))
    assert "D-01" in _rules(report)


def test_whitelist_model_ids_must_match_models_bidirectionally(tmp_path: Path) -> None:
    payload = _payload()
    payload["whitelist_model_ids"] = ["custom-model-ghost"]
    report = validate_registry(_make_root(tmp_path, payload))
    assert "B-01" in _rules(report)
    messages = [finding.message for finding in report.errors if finding.rule == "B-01"]
    assert any("missing from whitelist_model_ids" in message for message in messages)
    assert any("without a whitelist=true model" in message for message in messages)


def test_verified_requires_source_url_or_confirmation_record(tmp_path: Path) -> None:
    payload = _payload()
    capability = payload["models"][0]["capability_definitions"][0]
    capability["evidenceStatus"] = "VERIFIED"
    capability["sourceUrls"] = []
    report = validate_registry(_make_root(tmp_path, payload))
    assert "G-02" in _rules(report)


@pytest.mark.parametrize(
    "bad_url",
    [
        "not-a-url",
        "",
        "ftp://cloud.tencent.com/document/product/1823/132248",
        "{{OFFICIAL_DOC_URL}}",
        "https://example.com/document",
    ],
)
def test_invalid_source_url_is_a_failure(tmp_path: Path, bad_url: str) -> None:
    payload = _payload()
    payload["models"][0]["capability_definitions"][0]["sourceUrls"] = [bad_url]
    report = validate_registry(_make_root(tmp_path, payload))
    assert "H-01" in _rules(report)


def test_missing_rpm_qpm_is_warning_only(tmp_path: Path) -> None:
    payload = _payload()
    model = payload["models"][0]
    model["rate_limit"] = {"source": "tokenhub_endpoint_get"}
    receipt = model["tokenhub_whitelist"]
    receipt.pop("RPM")
    receipt.pop("QPM")
    report = validate_registry(_make_root(tmp_path, payload))
    assert report.errors == []
    assert report.ok is True
    warnings = [f for f in report.warnings if f.rule == "F-05"]
    assert len(warnings) == 2
    assert all(finding.model == "custom-model-example" for finding in warnings)


def test_parameter_mapping_must_reference_declared_parameter(tmp_path: Path) -> None:
    payload = _payload()
    binding = payload["models"][0]["capability_definitions"][0]["bindings"][0]
    binding["parameterMapping"] = {"missing_parameter": "target"}
    report = validate_registry(_make_root(tmp_path, payload))
    assert "E-07" in _rules(report)


def test_token_pricing_contradiction_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    payload["models"][0]["tokenhub_whitelist"]["TokenPricing"]["InputPrice"] = "0.9"
    report = validate_registry(_make_root(tmp_path, payload))
    assert "F-03" in _rules(report)


def test_verified_accepts_registered_internal_confirmation_record(tmp_path: Path) -> None:
    payload = _payload()
    capability = payload["models"][0]["capability_definitions"][0]
    capability["evidenceStatus"] = "VERIFIED"
    capability["sourceUrls"] = []
    capability["evidenceRecordIds"] = [
        "docs/models/custom-model-evidence-20261228.md#IC-TEST-01"
    ]
    document = tmp_path / "docs" / "models" / "custom-model-evidence-20261228.md"
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_text("### IC-TEST-01\n\n内部书面确认测试记录。\n", encoding="utf-8")
    report = validate_registry(_make_root(tmp_path, payload))
    assert report.errors == []
    assert report.ok is True
    assert "G-02" not in _rules(report, "WARN")


def test_unregistered_confirmation_record_is_a_failure(tmp_path: Path) -> None:
    payload = _payload()
    capability = payload["models"][0]["capability_definitions"][0]
    capability["evidenceStatus"] = "VERIFIED"
    capability["evidenceRecordIds"] = ["docs/models/missing.md#IC-404"]
    report = validate_registry(_make_root(tmp_path, payload))
    assert "G-03" in _rules(report)
    assert "G-02" in _rules(report)


def test_cli_json_exit_codes_follow_error_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_root(tmp_path)
    assert main(["--json"], root=root) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True
    assert output["errors"] == 0
    assert output["registry_files"] == ["configs/models/registry.tokenhub.custom-model.json"]

    payload = _payload()
    payload["models"][0]["harness_product"] = "tokenhub.unknown"
    _write_registry(root, payload)
    assert main(["--json"], root=root) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False
    assert output["errors"] >= 1
    assert any(
        finding["rule"] == "D-01" and finding["severity"] == "FAIL"
        for finding in output["findings"]
    )
