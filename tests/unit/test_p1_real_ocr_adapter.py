from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.capabilities.media.video.nodes import OCRInput, OCRNode
from app.core.config.settings import Settings
from app.core.media_factory import build_media_nodes
from app.core.observability.tracing import bind_trace_context
from app.infrastructure.media.adapters import OpenAICompatibleOCRAdapter
from app.infrastructure.persistence.database import Database
from app.infrastructure.storage.object_store import LocalObjectStore
from app.infrastructure.vector.store import SqliteVectorStore


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "ocr.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        ocr_backend="openai_compatible",
        ocr_base_url="https://ocr.example.test/v1",
        ocr_api_key="unit-ocr-key",
        ocr_model="unit-ocr-model",
        ocr_timeout_ms=5000,
    )
    values.update(overrides)
    return Settings(**values)


class FakeOCRClient:
    def __init__(self, status_code=200, content=None):
        self.status_code = status_code
        self.content = content
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return SimpleNamespace(
            status_code=self.status_code,
            json=lambda: {
                "choices": [{"message": {"content": self.content}}]
            },
        )


def test_ocr_adapter_sends_real_keyframe_image_and_parses_blocks(tmp_path: Path) -> None:
    from PIL import Image

    settings = _settings(tmp_path)
    path = settings.object_dir / "frames" / "frame.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (80, 40), "white").save(path, format="PNG")
    content = json.dumps({"text": "HELLO OCR", "blocks": ["HELLO OCR"], "confidence": 0.87})
    content = "```json\n" + content + "\n```"
    client = FakeOCRClient(content=content)
    adapter = OpenAICompatibleOCRAdapter(OCRNode(), settings, client=client)
    with bind_trace_context("trace_ocr_unit"):
        result = adapter.execute(OCRInput(image_uri="local://frames/frame.png"))
    assert result.ocr_text == "HELLO OCR"
    assert result.blocks == ["HELLO OCR"]
    assert result.confidence == 0.87
    assert result.backend == "openai_compatible"
    assert result.requested_backend == "openai_compatible"
    assert result.degraded is False
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"] == "https://ocr.example.test/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer unit-ocr-key"
    assert call["headers"]["traceparent"].startswith("00-")
    assert call["json"]["model"] == "unit-ocr-model"
    user = call["json"]["messages"][1]["content"]
    assert user[0]["type"] == "text"
    assert user[1]["type"] == "image_url"
    assert user[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_ocr_adapter_degrades_visibly_on_http_error_or_missing_config(tmp_path: Path) -> None:
    settings = _settings(tmp_path, ocr_base_url="https://ocr.example.test/v1")
    from PIL import Image

    path = settings.object_dir / "frame.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), "black").save(path, format="PNG")
    adapter = OpenAICompatibleOCRAdapter(OCRNode(), settings, client=FakeOCRClient(status_code=503))
    failed = adapter.execute(OCRInput(image_uri="local://frame.png"))
    assert failed.backend == "mock" and failed.requested_backend == "openai_compatible"
    assert failed.degraded is True
    assert failed.degradation_reason == "ocr_http_status:503"
    assert failed.ocr_text.startswith("外景")  # explicit fallback text, marked degraded

    unconfigured = OpenAICompatibleOCRAdapter(
        OCRNode(), _settings(tmp_path / "no-key", ocr_api_key=None)
    )
    missing = unconfigured.run(OCRInput(image_uri="local://frame.png"))
    assert missing.degraded is True
    assert missing.degradation_reason == "missing_credentials:ocr"

    db = Database(settings.db_path)
    db.init_schema()
    nodes = build_media_nodes(
        LocalObjectStore(settings.object_dir), SqliteVectorStore(db), settings
    )
    assert isinstance(nodes["ocr"], OpenAICompatibleOCRAdapter)
