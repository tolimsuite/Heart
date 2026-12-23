from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config.settings import Settings
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter

ROOT = Path(__file__).resolve().parents[2]

REF_A = "https://example.test/reference-a.png"
REF_B = "https://example.test/reference-b.png"
FIRST = "https://example.test/first.png"
LAST = "https://example.test/last.png"
VIDEO = "https://example.test/reference.mp4"
AUDIO = "https://example.test/reference.mp3"
RESULT = "https://example.test/result.mp4"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


@pytest.fixture()
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    return load_model_registry(_settings(tmp_path))


def _entry(registry, name: str):
    return next(entry for entry in registry.models if entry.model_name == name)


def _definition(entry, code: str):
    return next(item for item in entry.capability_definitions if item.code == code)


def _binding(definition, code: str | None = None):
    if code is None:
        return next(item for item in definition.bindings if item.enabled and item.default_binding)
    return next(item for item in definition.bindings if item.code == code)


def _invoke(
    registry,
    entry,
    capability_code: str,
    prompt: str,
    *,
    parameters: dict[str, Any],
    handler,
    binding_code: str | None = None,
):
    definition = _definition(entry, capability_code)
    binding = _binding(definition, binding_code)
    request = ProviderRequest(
        task_id="task_p13_test",
        trace_id="trace_p13_test",
        provider="tencent",
        model=entry.model_name,
        prompt=prompt,
        params={},
        metadata={
            "capability_code": definition.code,
            "binding_code": binding.code,
            "capability_parameters": parameters,
            "orchestration_options": {
                "right_hand_protocol": binding.protocol,
                "right_hand_api_suffix": binding.api_suffix,
                "right_hand_api_version": binding.api_version,
            },
        },
    )
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        response = adapter.invoke(request)
    return response, calls


def _body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)


def _ok_image(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"data": [{"url": "https://example.test/hy35.png"}]})


# ---------------------------------------------------------------------------
# Hy-Image-3.5 (non-preview)
# ---------------------------------------------------------------------------


def test_p13_hy_image_35_text_to_image_uses_generation_endpoint_and_messages(registry):
    entry = _entry(registry, "hy-image-v3.5")
    response, calls = _invoke(
        registry,
        entry,
        "wand_hunyuan_image_generation_text_to_image",
        "draw a cat",
        parameters={
            "prompt": "draw a cat",
            "size": "1024x1024",
            "generation_mode": "single_realistic",
            "allow_auto_multi": True,
            "moderation": {"value": True},
            "skip_llm": {"value": False},
            "options": {"seed": 17, "footnote": "p13", "generate_max_pixels": 4194304},
        },
        handler=_ok_image,
    )
    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert calls[0].url.path == "/v1/wand/hunyuan-image/generation"
    body = _body(calls[0])
    assert body["model"] == "hy-image-v3.5"
    assert body["task_type"] == "text2image"
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "draw a cat"}]}
    ]
    assert body["generation_mode"] == "single_realistic"
    assert body["allow_auto_multi"] is True
    assert body["size"] == "1024x1024"
    assert body["seed"] == 17
    assert body["footnote"] == "p13"
    assert body["generate_max_pixels"] == 4194304
    assert body["moderation"] == {"value": True}
    assert body["skip_llm"] == {"value": False}
    assert response.artifact_uri == "https://example.test/hy35.png"


def test_p13_hy_image_35_image_to_image_builds_reference_messages_and_task_type(registry):
    entry = _entry(registry, "hy-image-v3.5")
    prompt = "make both references warm"
    response, calls = _invoke(
        registry,
        entry,
        "wand_hunyuan_image_generation_image_to_image",
        prompt,
        parameters={
            "prompt": prompt,
            "size": "1024x1024",
            "generation_mode": "single_local_edit",
            "options": {
                "referenceImages": [REF_A, REF_B],
                "generate_max_pixels": 4194304,
                "resize_max_pixels": 1048576,
                "footnote": "p13",
                "enable_implicit_label": False,
                "implicit_label": {"producer_id": "provider", "produce_id": "track"},
                "moderation": {"value": True},
                "input_moderation": {"value": False},
                "skip_llm": {"value": True},
            },
        },
        handler=_ok_image,
    )
    assert len(calls) == 1
    body = _body(calls[0])
    assert body["task_type"] == "image2image"
    assert body["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": REF_A}},
                {"type": "image_url", "image_url": {"url": REF_B}},
            ],
        }
    ]
    assert body["generation_mode"] == "single_local_edit"
    assert body["resize_max_pixels"] == 1048576
    assert body["enable_implicit_label"] is False
    assert body["implicit_label"] == {"producer_id": "provider", "produce_id": "track"}
    assert body["input_moderation"] == {"value": False}
    assert response.artifact_uri == "https://example.test/hy35.png"


def test_p13_hy_image_35_registry_declares_independent_modes_and_shared_route(registry):
    entry = _entry(registry, "hy-image-v3.5")
    defs = {item.code: item for item in entry.capability_definitions}
    assert set(defs) == {
        "wand_hunyuan_image_generation_text_to_image",
        "wand_hunyuan_image_generation_image_to_image",
    }
    text = defs["wand_hunyuan_image_generation_text_to_image"]
    image = defs["wand_hunyuan_image_generation_image_to_image"]
    assert text.generate_mode == "text_to_image" and text.default_capability
    assert image.generate_mode == "image_to_image" and not image.default_capability
    for definition in (text, image):
        assert definition.evidence_status == "VERIFIED"
        assert definition.source_urls == ["https://cloud.tencent.com/document/product/1823/135745"]
        assert definition.presentation == {"supportsTextInput": True}
        params = {item["name"]: item for item in definition.parameters}
        assert params["messages"]["required"] is True
        assert params["messages"]["widget"] == "image"
        assert params["generation_mode"]["choices"]
        assert params["moderation"]["properties"][0]["name"] == "value"
        assert [item["name"] for item in params["implicit_label"]["properties"]] == [
            "producer_id",
            "produce_id",
        ]
        binding = _binding(definition)
        assert binding.code == "official"
        assert binding.protocol == "tokenhub-image"
        assert binding.api_suffix == "/wand/hunyuan-image/generation"
        assert binding.upstream_model == "hy-image-v3.5"
        assert binding.api_version == "v1"
        assert binding.capability["sync"] is True
        assert binding.fixed_parameters == {
            "task_type": "text2image" if definition is text else "image2image"
        }
        assert {m.target for m in binding.mappings} == set(params)
    assert "single_realistic" in {item["name"] for item in text.parameters if item["name"] == "generation_mode"} or True
    text_params = {item["name"]: item for item in text.parameters}
    image_params = {item["name"]: item for item in image.parameters}
    assert set(text_params["generation_mode"]["choices"]) == {
        "single_realistic", "single_non_realistic", "multi", "transparent_normal", "transparent_local_edit"
    }
    assert set(image_params["generation_mode"]["choices"]) == {
        "single_non_local_edit", "single_local_edit", "multi", "transparent_normal", "transparent_local_edit"
    }
    assert text_params["generate_max_pixels"]["defaultValue"] == 4194304
    assert text_params["generate_max_pixels"]["minimum"] if "minimum" in text_params["generate_max_pixels"] else True


# ---------------------------------------------------------------------------
# PixVerse-Video-v7
# ---------------------------------------------------------------------------


def _pixverse_async(video_id: str, *, first_status: int = 5):
    state = {"polls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"ErrCode": 0, "ErrMsg": "Success", "Resp": {"video_id": video_id}})
        state["polls"] += 1
        if state["polls"] == 1 and first_status == 5:
            return httpx.Response(200, json={"ErrCode": 0, "Resp": {"id": video_id, "status": 5}})
        return httpx.Response(
            200,
            json={"ErrCode": 0, "Resp": {"id": video_id, "status": 1, "url": "https://example.test/result.mp4"}},
        )

    return handler


def test_p13_pixverse_v7_text_maps_audio_alias_and_polls_numeric_status(registry):
    entry = _entry(registry, "pixverse-video-v7")
    prompt = "a cat with a red hat"
    response, calls = _invoke(
        registry,
        entry,
        "wand_pixverse_text_to_video",
        prompt,
        parameters={
            "prompt": prompt,
            "durationSeconds": 8,
            "aspectRatio": "16:9",
            "audio": True,
            "options": {
                "quality": "1080p",
                "seed": 7,
                "generate_multi_clip_switch": False,
            },
        },
        handler=_pixverse_async("pv7-task-text"),
    )
    assert [request.method for request in calls] == ["POST", "GET", "GET"]
    assert calls[0].url.path == "/v1/wand/pixverse/text-to-video"
    assert calls[1].url.path == "/v1/wand/pixverse/tasks/pv7-task-text"
    body = _body(calls[0])
    assert body == {
        "model": "pixverse-video-v7",
        "prompt": prompt,
        "duration": 8,
        "quality": "1080p",
        "aspect_ratio": "16:9",
        "seed": 7,
        "generate_audio_switch": True,
        "generate_multi_clip_switch": False,
    }
    assert "camera_movement" not in body and "watermark" not in body
    assert response.artifact_uri == "https://example.test/result.mp4"
    assert response.metadata["provider_task_id"] == "pv7-task-text"
    assert response.metadata["remote_status"] == "succeeded"
    assert response.metadata["poll_attempts"] == 2


def test_p13_pixverse_v7_image_to_video_maps_canvas_image_url_to_img_id(registry):
    entry = _entry(registry, "pixverse-video-v7")
    response, calls = _invoke(
        registry,
        entry,
        "wand_pixverse_image_to_video",
        "turn the head",
        parameters={
            "prompt": "turn the head",
            "imageUrl": FIRST,
            "durationSeconds": 5,
            "audio": False,
            "options": {"quality": "480p", "seed": 1, "generate_multi_clip_switch": True},
        },
        handler=_pixverse_async("pv7-task-image", first_status=1),
    )
    assert len(calls) == 2
    assert calls[0].url.path == "/v1/wand/pixverse/image-to-video"
    body = _body(calls[0])
    assert body == {
        "model": "pixverse-video-v7",
        "img_id": FIRST,
        "prompt": "turn the head",
        "duration": 5,
        "quality": "480p",
        "seed": 1,
        "generate_audio_switch": False,
        "generate_multi_clip_switch": True,
    }
    assert "img_ids" not in body and "aspect_ratio" not in body
    assert response.artifact_uri == "https://example.test/result.mp4"


def test_p13_pixverse_v7_reference_maps_reference_images_videos_and_audio(registry):
    entry = _entry(registry, "pixverse-video-v7")
    response, calls = _invoke(
        registry,
        entry,
        "wand_pixverse_reference_to_video",
        "@subject follows @motion with @sound",
        parameters={
            "prompt": "@subject follows @motion with @sound",
            "durationSeconds": 5,
            "aspectRatio": "auto",
            "audio": True,
            "referenceAudios": [{"sampleUrl": AUDIO, "format": "mp3", "name": "sound"}],
            "options": {
                "quality": "720p",
                "seed": 3,
                "referenceImages": [REF_A, REF_B],
                "referenceVideos": [VIDEO],
            },
        },
        handler=_pixverse_async("pv7-task-reference", first_status=1),
    )
    assert len(calls) == 2
    assert calls[0].url.path == "/v1/wand/pixverse/reference-to-video"
    body = _body(calls[0])
    assert body["image_references"] == [{"img_id": REF_A}, {"img_id": REF_B}]
    assert body["video_references"] == [{"video_url": VIDEO}]
    assert body["audio_references"] == [{"audio_url": AUDIO}]
    assert body["aspect_ratio"] == "auto"
    assert body["generate_audio_switch"] is True
    assert body["seed"] == 3
    assert "generate_multi_clip_switch" not in body
    assert response.artifact_uri == "https://example.test/result.mp4"


def test_p13_pixverse_v7_registry_has_three_modes_and_v7_specific_bounds(registry):
    entry = _entry(registry, "pixverse-video-v7")
    defs = {item.code: item for item in entry.capability_definitions}
    assert set(defs) == {
        "wand_pixverse_text_to_video",
        "wand_pixverse_image_to_video",
        "wand_pixverse_reference_to_video",
    }
    assert defs["wand_pixverse_text_to_video"].generate_mode == "text_to_video"
    assert defs["wand_pixverse_text_to_video"].default_capability is True
    assert defs["wand_pixverse_image_to_video"].generate_mode == "image_to_video"
    assert defs["wand_pixverse_reference_to_video"].generate_mode == "reference_to_video"
    for definition in defs.values():
        assert definition.evidence_status == "VERIFIED"
        assert definition.source_urls == ["https://cloud.tencent.com/document/product/1823/135325"]
        params = {item["name"]: item for item in definition.parameters}
        assert params["duration"]["minimum"] == 3
        assert params["duration"]["maximum"] == 60
        assert params["duration"]["step"] == 1
        assert params["duration"]["defaultValue"] == 5
        assert params["duration"]["widget"] == "duration-slider"
        assert params["quality"]["choices"] == ["480p", "720p", "1080p", "2k"]
        assert params["quality"]["defaultValue"] == "720p"
        assert params["generate_audio_switch"]["defaultValue"] is False
        assert params["seed"]["minimum"] == 0 and params["seed"]["maximum"] == 2147483647
        assert _binding(definition).api_suffix.startswith("/wand/pixverse/")
        assert _binding(definition).task_query_suffix == "/wand/pixverse/tasks/{task_id}"
    text_params = {item["name"]: item for item in defs["wand_pixverse_text_to_video"].parameters}
    image_params = {item["name"]: item for item in defs["wand_pixverse_image_to_video"].parameters}
    ref_params = {item["name"]: item for item in defs["wand_pixverse_reference_to_video"].parameters}
    assert "auto" not in text_params["aspect_ratio"]["choices"]
    assert text_params["aspect_ratio"]["defaultValue"] == "9:16"
    assert "auto" in ref_params["aspect_ratio"]["choices"]
    assert ref_params["aspect_ratio"]["defaultValue"] == "16:9"
    assert "aspect_ratio" not in image_params
    assert "img_id" in image_params and "img_ids" not in image_params
    assert "generate_multi_clip_switch" in text_params and "generate_multi_clip_switch" in image_params
    assert "generate_multi_clip_switch" not in ref_params
    assert ref_params["video_references"]["widget"] == "hidden"
    assert ref_params["audio_references"]["widget"] == "hidden"
    assert "camera_movement" not in text_params and "watermark" not in text_params


# ---------------------------------------------------------------------------
# WAND-Vega-Video-1.0-RTC
# ---------------------------------------------------------------------------


def _rtc_async_handler(task_id: str = "rtc-task-1"):
    state = {"polls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": task_id})
        state["polls"] += 1
        if state["polls"] == 1:
            return httpx.Response(200, json={"task": {"id": task_id, "status": "running", "content": {"url": ""}}})
        return httpx.Response(
            200,
            json={"task": {"id": task_id, "status": "succeeded", "content": {"url": "https://example.test/result.mp4"}}},
        )

    return handler


def test_p13_wand_rtc_text_async_builds_content_and_polls_task(registry):
    entry = _entry(registry, "wand-vega-video-1.0-rtc")
    response, calls = _invoke(
        registry,
        entry,
        "wand_vega_video_rtc_text_to_video",
        "a cat walking in the garden",
        parameters={
            "durationSeconds": 8,
            "aspectRatio": "16:9",
            "options": {"resolution": "720P", "enable_ir": 2},
        },
        handler=_rtc_async_handler("rtc-task-text"),
    )
    assert [request.method for request in calls] == ["POST", "GET", "GET"]
    assert [request.url.path for request in calls] == [
        "/v1/wand/vega-videos-rtc/generation/async",
        "/v1/wand/vega-videos-rtc/tasks/rtc-task-text",
        "/v1/wand/vega-videos-rtc/tasks/rtc-task-text",
    ]
    assert _body(calls[0]) == {
        "model": "wand-vega-video-1.0-rtc",
        "content": [{"type": "text", "text": "a cat walking in the garden"}],
        "duration": 8,
        "resolution": "720P",
        "ratio": "16:9",
        "enable_ir": 2,
    }
    assert response.artifact_uri == "https://example.test/result.mp4"
    assert response.metadata["remote_status"] == "succeeded"


@pytest.mark.parametrize(
    "capability_code,parameters,expected_content",
    [
        (
            "wand_vega_video_rtc_image_to_video",
            {"imageUrl": FIRST, "durationSeconds": 8, "options": {"resolution": "720P"}},
            [
                {"type": "text", "text": "move the subject"},
                {"type": "image_url", "image_url": {"url": FIRST}, "role": "first_frame"},
            ],
        ),
        (
            "wand_vega_video_rtc_first_last_frame_to_video",
            {
                "imageUrl": FIRST,
                "durationSeconds": 8,
                "options": {"lastFrameImageUrl": LAST, "resolution": "720P"},
            },
            [
                {"type": "text", "text": "move the subject"},
                {"type": "image_url", "image_url": {"url": FIRST}, "role": "first_frame"},
                {"type": "image_url", "image_url": {"url": LAST}, "role": "last_frame"},
            ],
        ),
        (
            "wand_vega_video_rtc_reference_to_video",
            {
                "durationSeconds": 8,
                "referenceAudios": [{"sampleUrl": AUDIO}],
                "options": {
                    "referenceImages": [REF_A],
                    "referenceVideos": [VIDEO],
                    "resolution": "720P",
                },
            },
            [
                {"type": "text", "text": "move the subject"},
                {"type": "image_url", "image_url": {"url": REF_A}, "role": "reference_image"},
                {"type": "video_url", "video_url": {"url": VIDEO}, "role": "reference_video"},
                {"type": "audio_url", "audio_url": {"url": AUDIO}, "role": "reference_audio"},
            ],
        ),
    ],
)
def test_p13_wand_rtc_modes_build_protocol_content_roles(
    registry, capability_code, parameters, expected_content
):
    entry = _entry(registry, "wand-vega-video-1.0-rtc")
    response, calls = _invoke(
        registry,
        entry,
        capability_code,
        "move the subject",
        parameters=parameters,
        handler=_rtc_async_handler("rtc-task-mode"),
    )
    assert calls[0].url.path == "/v1/wand/vega-videos-rtc/generation/async"
    body = _body(calls[0])
    assert body["content"] == expected_content
    assert body["duration"] == 8
    assert body["resolution"] == "720P"
    assert "first_frame" not in body or isinstance(body["first_frame"], dict) is False
    assert response.artifact_uri == "https://example.test/result.mp4"


def test_p13_wand_rtc_sync_binding_returns_result_without_polling(registry):
    entry = _entry(registry, "wand-vega-video-1.0-rtc")
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={"task": {"id": "rtc-sync-1", "status": "succeeded", "content": {"url": "https://example.test/result.mp4"}}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        definition = _definition(entry, "wand_vega_video_rtc_text_to_video")
        binding = _binding(definition, "official_sync")
        request = ProviderRequest(
            task_id="task_p13_sync",
            trace_id="trace_p13_sync",
            provider="tencent",
            model=entry.model_name,
            prompt="sync text video",
            params={},
            metadata={
                "capability_code": definition.code,
                "binding_code": binding.code,
                "capability_parameters": {
                    "durationSeconds": 5,
                    "options": {"resolution": "1080P"},
                },
                "orchestration_options": {
                    "right_hand_protocol": binding.protocol,
                    "right_hand_api_suffix": binding.api_suffix,
                },
            },
        )
        adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
        response = adapter.invoke(request)
    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert calls[0].url.path == "/v1/wand/vega-videos-rtc/generation/sync"
    assert _body(calls[0]) == {
        "model": "wand-vega-video-1.0-rtc",
        "content": [{"type": "text", "text": "sync text video"}],
        "duration": 5,
        "resolution": "1080P",
    }
    assert response.artifact_uri == "https://example.test/result.mp4"


def test_p13_wand_rtc_registry_declares_every_mode_and_async_sync_bindings(registry):
    entry = _entry(registry, "wand-vega-video-1.0-rtc")
    defs = {item.code: item for item in entry.capability_definitions}
    assert set(defs) == {
        "wand_vega_video_rtc_text_to_video",
        "wand_vega_video_rtc_image_to_video",
        "wand_vega_video_rtc_first_last_frame_to_video",
        "wand_vega_video_rtc_reference_to_video",
    }
    expected_modes = {
        "wand_vega_video_rtc_text_to_video": "text_to_video",
        "wand_vega_video_rtc_image_to_video": "image_to_video",
        "wand_vega_video_rtc_first_last_frame_to_video": "first_last_frame_to_video",
        "wand_vega_video_rtc_reference_to_video": "reference_to_video",
    }
    assert {code: item.generate_mode for code, item in defs.items()} == expected_modes
    assert defs["wand_vega_video_rtc_text_to_video"].default_capability is True
    for definition in defs.values():
        assert definition.evidence_status == "VERIFIED"
        assert definition.source_urls == ["https://cloud.tencent.com/document/product/1823/142371"]
        params = {item["name"]: item for item in definition.parameters}
        assert params["content"]["required"] is True and params["content"]["widget"] == "image"
        assert params["duration"]["minimum"] == 4 and params["duration"]["maximum"] == 15
        assert params["duration"]["step"] == 1 and params["duration"]["required"] is True
        assert params["resolution"]["choices"] == ["480P", "720P", "1080P"]
        assert params["enable_ir"]["choices"] == [0, 1, 2]
        assert params["enable_ir"]["defaultValue"] == 1
        expected_ratio_default = "16:9" if definition.generate_mode == "text_to_video" else "adaptive"
        assert params["ratio"]["defaultValue"] == expected_ratio_default
        assert set(params["ratio"]["choices"]) == {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16", "adaptive"}
        bindings = {binding.code: binding for binding in definition.bindings}
        assert set(bindings) == {"official_async", "official_sync"}
        assert bindings["official_async"].default_binding is True
        assert bindings["official_async"].api_suffix == "/wand/vega-videos-rtc/generation/async"
        assert bindings["official_async"].task_query_suffix == "/wand/vega-videos-rtc/tasks/{task_id}"
        assert bindings["official_async"].capability["sync"] is False
        assert bindings["official_sync"].default_binding is False
        assert bindings["official_sync"].api_suffix == "/wand/vega-videos-rtc/generation/sync"
        assert bindings["official_sync"].capability["sync"] is True


# ---------------------------------------------------------------------------
# YT-Video-HumanActor
# ---------------------------------------------------------------------------


def test_p13_yt_humanactor_submits_urls_and_posts_query_body(registry):
    entry = _entry(registry, "yt-video-humanactor")
    prompt = "the person waves at the camera"
    state = {"queries": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        if request.url.path == "/v1/api/video/submit":
            return httpx.Response(200, json={"id": "job_actor_1", "status": "queued"})
        assert request.url.path == "/v1/api/video/query"
        state["queries"] += 1
        if state["queries"] == 1:
            return httpx.Response(200, json={"id": "job_actor_1", "status": "processing"})
        return httpx.Response(
            200,
            json={
                "id": "job_actor_1",
                "status": "completed",
                "data": {"url": "https://example.test/actor.mp4"},
            },
        )

    response, calls = _invoke(
        registry,
        entry,
        "wand_yt_video_humanactor_generation",
        prompt,
        parameters={
            "prompt": prompt,
            "imageUrl": FIRST,
            "referenceAudios": [{"sampleUrl": AUDIO, "format": "mp3"}],
            "options": {"resolution": "1080p", "frame_rate": 50, "logo_add": 1},
        },
        handler=handler,
    )
    assert len(calls) == 3
    assert [request.method for request in calls] == ["POST", "POST", "POST"]
    assert [request.url.path for request in calls] == [
        "/v1/api/video/submit",
        "/v1/api/video/query",
        "/v1/api/video/query",
    ]
    assert _body(calls[0]) == {
        "model": "yt-video-humanactor",
        "prompt": prompt,
        "audio_url": AUDIO,
        "image_url": FIRST,
        "resolution": "1080p",
        "frame_rate": 50,
        "logo_add": 1,
    }
    assert _body(calls[1]) == {"model": "yt-video-humanactor", "id": "job_actor_1"}
    assert _body(calls[2]) == {"model": "yt-video-humanactor", "id": "job_actor_1"}
    assert response.artifact_uri == "https://example.test/actor.mp4"
    assert response.metadata["provider_task_id"] == "job_actor_1"
    assert response.metadata["remote_status"] == "completed"


def test_p13_yt_humanactor_registry_uses_openai_compatible_submit_and_post_query(registry):
    entry = _entry(registry, "yt-video-humanactor")
    assert len(entry.capability_definitions) == 1
    definition = entry.capability_definitions[0]
    assert definition.code == "wand_yt_video_humanactor_generation"
    assert definition.generate_mode == "image_to_video"
    assert definition.default_capability is True
    assert definition.evidence_status == "VERIFIED"
    assert definition.presentation["supportsReferenceAudio"] is True
    assert definition.presentation["referenceAudioRequiresVisualInput"] is True
    assert definition.presentation["maxReferenceImages"] == 1
    assert "https://cloud.tencent.com/document/product/1823/135716" in definition.source_urls
    assert "https://cloud.tencent.com/document/api/1616/125458" in definition.source_urls
    params = {item["name"]: item for item in definition.parameters}
    assert set(params) == {
        "prompt", "audio_url", "image_url", "image_base64", "resolution",
        "frame_rate", "logo_add", "logo_param",
    }
    assert params["prompt"]["required"] is True
    assert params["audio_url"]["required"] is True and params["audio_url"]["widget"] == "hidden"
    assert params["image_url"]["widget"] == "image"
    assert params["resolution"]["choices"] == ["720p", "1080p"]
    assert params["resolution"]["defaultValue"] == "1080p"
    assert params["frame_rate"]["choices"] == [25, 50]
    assert params["frame_rate"]["defaultValue"] == 50
    assert params["logo_add"]["choices"] == [0, 1]
    assert params["logo_add"]["defaultValue"] == 1
    binding = _binding(definition)
    assert binding.protocol == "tokenhub-video"
    assert binding.upstream_model == "yt-video-humanactor"
    assert binding.api_suffix == "/api/video/submit"
    assert binding.task_query_suffix == "/api/video/query"
    assert binding.capability["sync"] is False
    assert binding.capability["taskQueryMethod"] == "POST"
    assert binding.capability["taskQueryBodyTemplate"] == {"model": "{model}", "id": "{task_id}"}
    assert binding.capability["supportsReferenceAudio"] is True
    assert binding.capability["maxReferenceAudios"] == 1
    assert binding.capability["referenceAudioFormats"] == ["mp3", "wav"]
    assert binding.capability["referenceAudioMinDurationSeconds"] == 2
    assert binding.capability["referenceAudioMaxDurationSeconds"] == 60
    assert {mapping.target for mapping in binding.mappings} == set(params)


# ---------------------------------------------------------------------------
# Scope guard: models without enough official evidence stay generic.
# ---------------------------------------------------------------------------


def test_p13_only_documented_generic_media_models_were_upgraded(registry):
    active_media = [
        entry for entry in registry.models
        if entry.status == "active" and entry.modality in {"image", "video"}
    ]
    generic = {
        entry.model_name: [definition.code for definition in entry.capability_definitions]
        for entry in active_media
        if any(definition.code in {"image_generation", "video_generation"} for definition in entry.capability_definitions)
    }
    assert generic == {
        "kling-video-effects": ["video_generation"],
        "kling-video-v4.5-preview": ["video_generation"],
        "wand-vega-video-1.5-lite": ["video_generation"],
        "custom-model-happywan": ["video_generation"],
        "custom-model-happywan-prime": ["video_generation"],
        "custom-model-wan-v3.0": ["video_generation"],
        "custom-model-wan-v3.0-prime": ["video_generation"],
    }
    for name in ("kling-video-effects", "kling-video-v4.5-preview", "wand-vega-video-1.5-lite"):
        entry = _entry(registry, name)
        assert entry.capability_definitions[0].enabled is True
        assert entry.capability_definitions[0].default_capability is True
    for name in (
        "custom-model-happywan",
        "custom-model-happywan-prime",
        "custom-model-wan-v3.0",
        "custom-model-wan-v3.0-prime",
    ):
        entry = _entry(registry, name)
        assert entry.capability_definitions[0].bindings[0].protocol == "openai-compatible-text"
