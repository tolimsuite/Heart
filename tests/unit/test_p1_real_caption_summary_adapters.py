from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.capabilities.media.video.nodes import SummarizeInput, SummarizeNode, VisualCaptionInput, VisualCaptionNode
from app.core.config.settings import Settings
from app.core.media_factory import build_media_nodes
from app.core.observability.tracing import bind_trace_context
from app.infrastructure.media.adapters import OpenAICompatibleCaptionAdapter, OpenAICompatibleSummarizer
from app.infrastructure.persistence.database import Database
from app.infrastructure.storage.object_store import LocalObjectStore
from app.infrastructure.vector.store import SqliteVectorStore


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "media-ai.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        caption_backend="openai_compatible",
        summary_backend="openai_compatible",
        media_ai_base_url="https://media-ai.example.test/v1",
        media_ai_api_key="unit-media-key",
        media_caption_model="unit-caption",
        media_summary_model="unit-summary",
    )
    values.update(overrides)
    return Settings(**values)


class FakeClient:
    def __init__(self, content="", status_code=200):
        self.content = content
        self.status_code = status_code
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return SimpleNamespace(
            status_code=self.status_code,
            json=lambda: {"choices": [{"message": {"content": self.content}}]},
        )


def test_caption_adapter_sends_real_image_and_parses_json(tmp_path: Path) -> None:
    from PIL import Image

    settings = _settings(tmp_path)
    path = settings.object_dir / "frames" / "frame.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 24), "blue").save(path, format="PNG")
    content = "```json\n" + json.dumps({"caption": "A blue rectangle on white.", "confidence": 0.82}) + "\n```"
    client = FakeClient(content=content)
    with bind_trace_context("trace_caption_unit"):
        result = OpenAICompatibleCaptionAdapter(VisualCaptionNode(), settings, client=client).execute(
            VisualCaptionInput(description="mock desc", image_uri="local://frames/frame.png")
        )
    assert result.caption == "A blue rectangle on white."
    assert result.confidence == 0.82
    assert result.backend == "openai_compatible" and result.degraded is False
    call = client.calls[0]
    assert call["url"] == "https://media-ai.example.test/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer unit-media-key"
    assert call["headers"]["traceparent"].startswith("00-")
    assert call["json"]["model"] == "unit-caption"
    content_blocks = call["json"]["messages"][1]["content"]
    assert content_blocks[1]["type"] == "image_url"
    assert content_blocks[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_summary_adapter_uses_evidence_and_grounded_json(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    payload = SummarizeInput(
        description="a blue circle",
        caption="blue circle centered",
        asr_text="hello",
        ocr_text="TITLE",
        scene_index=1,
        shot_index=2,
    )
    content = json.dumps({
        "summary": "A blue circle appears with hello and TITLE.",
        "entities": ["blue circle"],
        "keywords": ["blue", "circle"],
        "quality_score": 0.77,
        "title": "Blue circle",
    })
    client = FakeClient(content=content)
    result = OpenAICompatibleSummarizer(SummarizeNode(), settings, client=client).execute(payload)
    assert result.summary.startswith("A blue circle appears")
    assert result.entities == ["blue circle"]
    assert result.keywords == ["blue", "circle"]
    assert result.quality_score == 0.77
    assert result.title == "Blue circle"
    assert result.backend == "openai_compatible" and result.degraded is False
    call = client.calls[0]
    assert call["json"]["model"] == "unit-summary"
    prompt = call["json"]["messages"][1]["content"]
    assert "a blue circle" in prompt and "hello" in prompt and "TITLE" in prompt
    assert "unit-media-key" not in json.dumps(result.model_dump())


def test_caption_and_summary_degrade_explicitly_and_factory_selects_real(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    from PIL import Image

    path = settings.object_dir / "frame.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(path, format="PNG")
    failed_caption = OpenAICompatibleCaptionAdapter(
        VisualCaptionNode(), settings, client=FakeClient(status_code=503)
    ).execute(VisualCaptionInput(description="fallback desc", image_uri="local://frame.png"))
    assert failed_caption.degraded is True and failed_caption.backend == "mock"
    assert failed_caption.degradation_reason == "caption_http_status:503"
    assert failed_caption.caption == "fallback desc"

    missing_summary = OpenAICompatibleSummarizer(
        SummarizeNode(), _settings(tmp_path / "no-key", media_ai_api_key=None)
    ).run(SummarizeInput(description="evidence"))
    assert missing_summary.degraded is True
    assert missing_summary.degradation_reason == "missing_credentials:summary"

    db = Database(settings.db_path)
    db.init_schema()
    nodes = build_media_nodes(
        LocalObjectStore(settings.object_dir), SqliteVectorStore(db), settings
    )
    assert isinstance(nodes["visual_caption"], OpenAICompatibleCaptionAdapter)
    assert isinstance(nodes["summarize_entity"], OpenAICompatibleSummarizer)
