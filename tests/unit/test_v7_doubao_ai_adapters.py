from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx

from app.capabilities.media.video.nodes import (
    EmbeddingInput,
    EmbeddingNode,
    SummarizeInput,
    SummarizeNode,
    VisualCaptionInput,
    VisualCaptionNode,
)
from app.core.config.settings import Settings
from app.infrastructure.media.doubao_ai import (
    DoubaoEmbeddingAI,
    DoubaoSummaryAI,
    DoubaoVisionCaptionAI,
)

ROOT = Path(__file__).resolve().parents[2]
TEST_KEY = "test" + "-key"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "v7.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        task_engine="queue",
        doubao_api_key=TEST_KEY,
    )
    values.update(overrides)
    return Settings(**values)


def _mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_doubao_vision_caption_real_adapter_contract(tmp_path: Path) -> None:
    captured: dict = {}
    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["auth"] = request.headers.get("authorization")
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"caption": "真实的视觉描述", "confidence": 0.88}, ensure_ascii=False)}}]})

    image = tmp_path / "frame.png"
    image.write_bytes(b"fake-png-for-contract")
    client = _mock_client(handler)
    adapter = DoubaoVisionCaptionAI(
        VisualCaptionNode(), _settings(tmp_path, doubao_vision_model="vision-test"), client=client
    )
    result = adapter.execute(VisualCaptionInput(image_uri=str(image), description="fallback"))
    client.close()

    assert result.caption == "真实的视觉描述"
    assert result.confidence == 0.88
    assert result.backend == "doubao_vision"
    assert result.degraded is False
    assert captured["path"] == "/api/v3/chat/completions"
    assert captured["auth"] == f"Bearer {TEST_KEY}"
    assert captured["json"]["model"] == "vision-test"
    content = captured["json"]["messages"][0]["content"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert base64.b64encode(b"fake-png-for-contract").decode() in content[1]["image_url"]["url"]


def test_doubao_summary_real_adapter_contract_and_fallback(tmp_path: Path) -> None:
    captured: dict = {}
    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["json"] = json.loads(request.content)
        verdict = {"summary": "雨夜街头角色撑伞。", "entities": ["角色", "雨夜"], "keywords": ["雨夜"], "quality_score": 0.91, "title": "雨夜"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(verdict, ensure_ascii=False)}}]})

    client = _mock_client(handler)
    adapter = DoubaoSummaryAI(
        SummarizeNode(), _settings(tmp_path, doubao_summary_model="summary-test"), client=client
    )
    result = adapter.execute(SummarizeInput(description="desc", caption="cap", asr_text="asr", ocr_text="ocr"))
    client.close()
    assert result.summary == "雨夜街头角色撑伞。"
    assert result.entities == ["角色", "雨夜"]
    assert result.quality_score == 0.91
    assert result.backend == "llm"
    assert result.degraded is False
    assert captured["json"]["model"] == "summary-test"
    assert captured["path"] == "/api/v3/chat/completions"
    assert "description" in captured["json"]["messages"][1]["content"]

    fallback = DoubaoSummaryAI(SummarizeNode(), _settings(tmp_path, doubao_summary_model=None))
    degraded = fallback.execute(SummarizeInput(description="desc", caption="cap"))
    assert degraded.degraded is True
    assert degraded.degradation_reason == "missing_model:doubao_summary"
    assert degraded.backend == "mock"


def test_doubao_embedding_real_adapter_contract(tmp_path: Path) -> None:
    captured: dict = {}
    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2, 0.3, 0.4]}]})

    class _VectorStore:
        def __init__(self) -> None:
            self.calls: list[tuple] = []
        def upsert(self, embedding_id, text, metadata, vector=None):
            self.calls.append((embedding_id, text, metadata, vector))

    store = _VectorStore()
    client = _mock_client(handler)
    adapter = DoubaoEmbeddingAI(
        EmbeddingNode(vector_store=store),
        _settings(tmp_path, doubao_embedding_model="embedding-test", vector_dimensions=4),
        client=client,
    )
    result = adapter.execute(EmbeddingInput(text="雨夜上海的霓虹街头", video_id="video_1", scene_index=1))
    client.close()
    assert result.dimensions == 4
    assert result.vector_preview == [0.1, 0.2, 0.3, 0.4]
    assert result.backend == "doubao"
    assert result.degraded is False
    assert captured["path"] == "/api/v3/embeddings"
    assert captured["json"] == {"model": "embedding-test", "input": "雨夜上海的霓虹街头"}
    assert len(store.calls) == 1
    assert store.calls[0][1] == "雨夜上海的霓虹街头"
    assert store.calls[0][2]["video_id"] == "video_1"
    assert store.calls[0][3] == [0.1, 0.2, 0.3, 0.4]


def test_doubao_ai_missing_credentials_or_http_error_degrades_explicitly(tmp_path: Path) -> None:
    missing = DoubaoVisionCaptionAI(
        VisualCaptionNode(), _settings(tmp_path, doubao_api_key=None, doubao_vision_model="vision-test")
    )
    result = missing.execute(VisualCaptionInput(description="fallback"))
    assert result.degraded is True
    assert result.backend == "mock"
    assert result.degradation_reason == "missing_credentials:doubao_vision"
    assert result.caption == "fallback"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "upstream unavailable"})

    client = _mock_client(handler)
    adapter = DoubaoSummaryAI(
        SummarizeNode(), _settings(tmp_path, doubao_summary_model="summary-test"), client=client
    )
    failed = adapter.execute(SummarizeInput(description="desc"))
    client.close()
    assert failed.degraded is True
    assert failed.degradation_reason == "doubao_http_status:500"
    assert failed.backend == "mock"


def test_media_factory_wires_selected_doubao_ai_backends(tmp_path: Path) -> None:
    from app.core.media_factory import build_media_nodes
    from app.infrastructure.storage.object_store import LocalObjectStore

    class _Store:
        def __init__(self):
            self.items = {}
        def put_bytes(self, key, data, content_type="application/octet-stream"):
            return "local://" + key
        def get_bytes(self, uri):
            return b""
        def exists(self, uri):
            return False
        def delete(self, uri):
            return False
    settings = _settings(
        tmp_path,
        caption_backend="doubao_vision",
        summary_backend="llm",
        embedding_backend="doubao",
    )
    nodes = build_media_nodes(LocalObjectStore(tmp_path / "objects"), _Store(), settings)
    assert isinstance(nodes["visual_caption"], DoubaoVisionCaptionAI)
    assert isinstance(nodes["summarize_entity"], DoubaoSummaryAI)
    assert isinstance(nodes["embedding"], DoubaoEmbeddingAI)
