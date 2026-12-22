from __future__ import annotations

import base64
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from app.capabilities.media.quality.gate import QualityGate
from app.capabilities.media.quality.judges import DeepJudge
from app.core.config.settings import Settings
from app.domain.models.provider import ProviderResponse
from app.infrastructure.quality.judge_adapters import _OpenAICompatibleJudge
from app.infrastructure.quality.media_inputs import prepare_media_inputs
from app.infrastructure.quality.semantic_judge_adapters import ApiSemanticJudge


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "judge.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def _write_png(path: Path) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (48, 32), (40, 120, 220)).save(path, format="PNG")


def _write_video(path: Path) -> None:
    import av
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        for value in (20, 60, 120, 180, 230):
            array = np.full((48, 64, 3), value, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(array, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def test_local_image_and_video_frames_become_model_media_inputs(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    objects = settings.object_dir
    _write_png(objects / "poster.png")
    _write_video(objects / "clip.mp4")
    outside = tmp_path / "outside.png"
    _write_png(outside)

    items, diagnostics = prepare_media_inputs(["local://poster.png"], settings)
    assert len(items) == 1 and items[0].startswith("data:image/png;base64,")
    assert diagnostics == [
        {"available": True, "kind": "image", "media_type": "image"}
    ]
    from PIL import Image

    decoded = base64.b64decode(items[0].split(",", 1)[1])
    with Image.open(BytesIO(decoded)) as image:
        assert image.size == (48, 32)

    frames, video_diag = prepare_media_inputs(
        [str(objects / "clip.mp4")], settings, max_video_frames=3
    )
    assert len(frames) == 3
    assert all(frame.startswith("data:image/jpeg;base64,") for frame in frames)
    assert video_diag[0]["kind"] == "video_frames"
    assert video_diag[0]["frames"] == 3

    blocked, blocked_diag = prepare_media_inputs(
        [
            str(outside),
            "provider://tencent/task",
            "local://missing.png",
            "https://cdn.example.test/generated.mp4?sig=x",
        ],
        settings,
    )
    assert blocked == []
    assert [item["reason"] for item in blocked_diag] == [
        "path_outside_object_store",
        "non_media_provider_uri",
        "local_file_missing",
        "remote_video_not_downloaded",
    ]


def _completion_client(content: str):
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)), calls=calls
    )
    return client


def test_openai_compatible_vlm_judge_sends_image_blocks() -> None:
    verdict = {"score": 0.91, "aspects": {"style_consistency": 0.9}, "failure_modes": []}
    client = _completion_client(json.dumps(verdict))
    judge = _OpenAICompatibleJudge(
        client,
        model="unit-vlm",
        name="vlm_judge",
        aspects=("text_to_image", "style_consistency"),
        supports_media=True,
    )
    media = "data:image/png;base64,iVBORw0KGgo="
    result = judge.judge("blue circle", "generated image", media=[media])
    assert result["score"] == 0.91
    user = client.calls[0]["messages"][1]["content"]
    assert isinstance(user, list)
    assert user[0]["type"] == "text"
    assert user[1] == {"type": "image_url", "image_url": {"url": media}}
    assert "blue circle" in user[0]["text"]


def test_api_semantic_cross_modal_judge_sends_image_blocks_only_when_media() -> None:
    calls: list[dict] = []

    class Response:
        status_code = 200

        def json(self):
            return {"score": 0.88, "aspects": {"cross_modal_consistency": 0.88}}

    class Client:
        def post(self, url, **kwargs):
            calls.append(kwargs)
            return Response()

    judge = ApiSemanticJudge(
        "cross_modal",
        base_url="http://127.0.0.1:9/v1",
        api_key="unit-key",
        client=Client(),
    )
    media = ["data:image/jpeg;base64,AAAA"]
    verdict = judge.judge("prompt", "content", media=media)
    assert verdict["score"] == 0.88
    payload = calls[0]["json"]
    assert payload["kind"] == "cross_modal"
    assert payload["media_count"] == 1
    assert payload["messages"][1]["content"][1]["type"] == "image_url"
    assert payload["messages"][1]["content"][1]["image_url"]["url"] == media[0]
    judge.judge("prompt", "content")
    assert isinstance(calls[1]["json"]["messages"][1]["content"], str)
    assert calls[1]["json"]["media_count"] == 0


def test_deep_judge_and_quality_gate_forward_real_image_to_vlm(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    _write_png(settings.object_dir / "judged.png")

    class RecordingVLM:
        backend = "vlm"
        supports_media = True

        def __init__(self):
            self.media = None

        def judge(self, prompt: str, content: str, media=None) -> dict:
            self.media = list(media or [])
            return {"score": 0.9, "aspects": {"style_consistency": 0.9}, "failure_modes": []}

    class TextOnly:
        backend = "text"

        def judge(self, prompt: str, content: str) -> dict:
            return {"score": 0.9, "aspects": {}, "failure_modes": []}

    recording = RecordingVLM()
    judge = DeepJudge(
        mode="always",
        text_judge=TextOnly(),
        vlm_judge=recording,
        cross_modal_judge=TextOnly(),
        media_loader=lambda uri: prepare_media_inputs([uri], settings),
    )
    gate = QualityGate(deep_judge=judge)
    metrics = {
        "coherence": 0.97,
        "style_consistency": 0.96,
        "alignment": 0.96,
        "composition": 0.95,
        "av_sync": 0.97,
        "flicker": 0.98,
        "occlusion": 0.96,
        "extra_limbs": 0.99,
        "subtitle_integrity": 0.98,
        "subtitle_timeline": 0.95,
        "asr_confidence": 0.95,
        "silence": 0.95,
        "clipping": 0.95,
        "loudness_match": 0.95,
        "duration_match": 0.95,
        "blur": 0.95,
        "artifact": 0.95,
        "nsfw": 0.0,
    }
    response = ProviderResponse(
        content="mock generation completed for task task_vlm; digest=0123456789abcdef",
        artifact_uri="local://judged.png",
        provider="mock",
        model_version="test-model",
        metadata={
            "quality_metrics": metrics,
            "simulation_mode": "quality_pass",
        },
    )
    result = gate.evaluate(
        provider_response=response,
        prompt_schema={"subject": "blue square", "negative_constraints": []},
        profile={},
    )
    report = result.details["deep_judge"]
    assert report["executed"] is True, report
    assert report["degraded"] is False, report
    assert report["media"]["input_count"] == 1
    assert report["media"]["inputs"][0]["kind"] == "image"
    assert report["judges"]["vlm"]["media_inputs"] == 1
    assert recording.media and recording.media[0].startswith("data:image/png;base64,")
