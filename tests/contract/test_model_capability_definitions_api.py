from __future__ import annotations


DEFINITION_CAMEL_FIELDS = {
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
}
BINDING_CAMEL_FIELDS = {
    "code",
    "protocol",
    "upstreamModel",
    "apiSuffix",
    "apiVersion",
    "taskQuerySuffix",
    "defaultBinding",
    "enabled",
    "capability",
    "presentation",
    "fixedParameters",
    "parameterMapping",
    "mappings",
}
DEFINITION_SNAKE_FIELDS = {
    "generate_mode",
    "default_capability",
    "evidence_status",
    "source_urls",
}
BINDING_SNAKE_FIELDS = {
    "upstream_model",
    "api_suffix",
    "api_version",
    "task_query_suffix",
    "default_binding",
    "fixed_parameters",
    "parameter_mapping",
}


def test_models_registry_emits_camel_case_capability_definitions_without_upstream(client) -> None:
    response = client.get("/api/v1/models/registry")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == len(body["models"]) == len(body["items"])
    for item in body["items"]:
        assert "capability_definitions" in item
        assert "capabilityDefinitions" not in item
        assert "upstream" not in item
        assert "route_key" in item and "routeKey" not in item
        assert "max_duration_ms" in item["capabilities"]
        assert "maxDurationMs" not in item["capabilities"]
        for definition in item["capability_definitions"]:
            assert DEFINITION_CAMEL_FIELDS <= set(definition)
            assert not (DEFINITION_SNAKE_FIELDS & set(definition))
            for binding in definition["bindings"]:
                assert BINDING_CAMEL_FIELDS <= set(binding)
                assert not (BINDING_SNAKE_FIELDS & set(binding))
                for mapping in binding["mappings"]:
                    assert set(mapping) == {"source", "target", "type"}

    by_name = {item["model_name"]: item for item in body["models"]}
    definitions = by_name["seedance-1-0-pro"]["capability_definitions"]
    assert len(definitions) == 1
    definition = definitions[0]
    assert definition["code"] == "video_generation"
    assert definition["generateMode"] == "text_to_video"
    assert definition["defaultCapability"] is True
    assert definition["enabled"] is True
    assert definition["evidenceStatus"] == "VERIFIED"
    assert "https://ai.volcengine.com/docs/ark-aihub/2647417" in definition["sourceUrls"]
    assert definition["parameters"]
    assert definition["rules"]

    binding = definition["bindings"][0]
    assert binding["protocol"] == "seedance-video"
    assert binding["upstreamModel"] == "doubao-seedance-1-0-pro-250528"
    assert binding["apiSuffix"] == "/contents/generations/tasks"
    assert binding["apiVersion"] == "v3"
    assert binding["taskQuerySuffix"] == "/contents/generations/tasks/{task_id}"
    assert binding["defaultBinding"] is True
    assert binding["capability"]
    assert binding["fixedParameters"] == {"watermark": False}
    assert binding["parameterMapping"]["duration"] == "duration"
    assert any(
        mapping["source"] == "prompt" and mapping["target"] == "content[0].text"
        for mapping in binding["mappings"]
    )

    assert by_name["seedance-1-0-lite"]["capability_definitions"] == []
    assert by_name["doubao-seed-1-6"]["capability_definitions"] == []
    assert by_name["seedance-1-0-pro"]["relay_ready"] is True

    filtered = client.get(
        "/api/v1/models/registry",
        params={"route_key": "RIGHT-HAND.VIDEO.SEEDANCE-PRO"},
    ).json()
    assert filtered["count"] == 1
    assert filtered["models"][0]["capability_definitions"] == definitions
    assert client.get(
        "/api/v1/models/registry", params={"provider": "seedance"}
    ).json()["count"] == 2


def test_registry_to_public_keeps_rich_capability_definitions(client) -> None:
    registry = client.app.state.container.model_registry
    public = registry.to_public()
    items = {item["model_name"]: item for item in public["models"]}
    definitions = items["seedance-1-0-pro"]["capability_definitions"]
    assert definitions
    assert definitions[0]["generateMode"] == "text_to_video"
    assert definitions[0]["bindings"][0]["upstreamModel"] == "doubao-seedance-1-0-pro-250528"
    assert items["seedance-1-0-lite"]["capability_definitions"] == []
    assert "route_key" in items["seedance-1-0-pro"]
    assert "routeKey" not in items["seedance-1-0-pro"]
