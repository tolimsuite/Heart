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
        if item["status"] == "active":
            assert item["capability_definitions"], item["route_key"]
            assert all(d["parameters"] for d in item["capability_definitions"]), item["route_key"]
        for definition in item["capability_definitions"]:
            assert DEFINITION_CAMEL_FIELDS <= set(definition)
            assert not (DEFINITION_SNAKE_FIELDS & set(definition))
            for binding in definition["bindings"]:
                assert BINDING_CAMEL_FIELDS <= set(binding)
                assert not (BINDING_SNAKE_FIELDS & set(binding))
                for mapping in binding["mappings"]:
                    assert set(mapping) == {"source", "target", "type"}

    by_name = {item["model_name"]: item for item in body["models"]}
    assert len(body["models"]) == 171
    assert {item["provider"] for item in body["models"]} == {"tencent"}
    definitions = by_name["minimax-video-h3-lite"]["capability_definitions"]
    assert len(definitions) == 1
    definition = definitions[0]
    assert definition["code"] == "wand_minimax_video_v2_generation"
    assert definition["generateMode"] == "text_to_video"
    assert definition["defaultCapability"] is True
    assert definition["enabled"] is True
    assert definition["evidenceStatus"] == "VERIFIED"
    assert "https://cloud.tencent.com/document/product/1823/135737" in definition["sourceUrls"]
    assert definition["parameters"]

    binding = definition["bindings"][0]
    assert binding["protocol"] == "tokenhub-video"
    assert binding["upstreamModel"] == "minimax-video-h3-lite"
    assert binding["apiSuffix"] == "/wand/minimax-video-v2/generation"
    assert binding["apiVersion"] == "v1"
    assert binding["defaultBinding"] is True
    assert binding["capability"]["tokenhubApi"] == "wand/minimax-video-v2/generation"
    assert any(
        mapping["source"] == "content" and mapping["target"] == "content"
        for mapping in binding["mappings"]
    )

    assert by_name["hy4-flash"]["capability_definitions"]
    assert by_name["hy4-flash"]["capability_definitions"][0]["parameters"]
    assert by_name["hy4-flash"]["relay_ready"] is True
    assert by_name["minimax-video-h3-lite"]["relay_ready"] is True

    filtered = client.get(
        "/api/v1/models/registry",
        params={"route_key": "TENCENT:MINIMAX-VIDEO-H3-LITE"},
    ).json()
    assert filtered["count"] == 1
    assert filtered["models"][0]["capability_definitions"] == definitions
    assert client.get(
        "/api/v1/models/registry", params={"provider": "tencent"}
    ).json()["count"] == 171


def test_registry_to_public_keeps_rich_capability_definitions(client) -> None:
    registry = client.app.state.container.model_registry
    public = registry.to_public()
    items = {item["model_name"]: item for item in public["models"]}
    definitions = items["minimax-video-h3-lite"]["capability_definitions"]
    assert definitions
    assert definitions[0]["generateMode"] == "text_to_video"
    assert definitions[0]["bindings"][0]["upstreamModel"] == "minimax-video-h3-lite"
    assert "route_key" in items["minimax-video-h3-lite"]
    assert "routeKey" not in items["minimax-video-h3-lite"]
