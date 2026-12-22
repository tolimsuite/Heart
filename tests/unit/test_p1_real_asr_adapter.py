from __future__ import annotations

import math
import wave
from pathlib import Path
from types import SimpleNamespace

from app.capabilities.media.video.nodes import ASRInput, ASRNode
from app.core.config.settings import Settings
from app.core.media_factory import build_media_nodes
from app.core.observability.tracing import bind_trace_context
from app.infrastructure.media.adapters import OpenAICompatibleASRAdapter
from app.infrastructure.persistence.database import Database
from app.infrastructure.storage.object_store import LocalObjectStore
from app.infrastructure.vector.store import SqliteVectorStore


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "asr.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        asr_backend="openai_compatible",
        asr_base_url="https://asr.example.test/v1",
        asr_api_key="unit-asr-key",
        asr_model="unit-asr-model",
        asr_timeout_ms=5000,
    )
    values.update(overrides)
    return Settings(**values)


def _write_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x01" * 400)


class FakeASRClient:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.payload = payload if payload is not None else {}
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return SimpleNamespace(status_code=self.status_code, json=lambda: self.payload)


def test_asr_adapter_uploads_real_audio_and_parses_transcript(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _write_wav(settings.object_dir / "audio" / "clip.wav")
    client = FakeASRClient(
        payload={
            "text": "hello heart",
            "language": "en",
            "segments": [{"avg_logprob": -0.1}, {"avg_logprob": -0.1}],
        }
    )
    adapter = OpenAICompatibleASRAdapter(ASRNode(), settings, client=client)
    with bind_trace_context("trace_asr_unit"):
        result = adapter.execute(ASRInput(audio_uri="local://audio/clip.wav"))
    assert result.asr_text == "hello heart"
    assert result.language == "en"
    assert result.confidence == round(math.exp(-0.1), 6)
    assert result.backend == "openai_compatible"
    assert result.degraded is False
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"] == "https://asr.example.test/v1/audio/transcriptions"
    assert call["headers"]["Authorization"] == "Bearer unit-asr-key"
    assert call["headers"]["traceparent"].startswith("00-")
    assert call["data"]["model"] == "unit-asr-model"
    filename, data, mime = call["files"]["file"]
    assert filename == "clip.wav"
    assert data.startswith(b"RIFF") and mime in {"audio/wav", "audio/x-wav"}
    assert "unit-asr-key" not in str(result.model_dump())


def test_asr_adapter_accepts_empty_real_transcript_and_degrades_explicitly(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _write_wav(tmp_path / "outside.wav")
    silent = OpenAICompatibleASRAdapter(
        ASRNode(), settings, client=FakeASRClient(payload={"text": "", "language": "en"})
    )
    wav = settings.object_dir / "clip.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    wav.write_bytes((tmp_path / "outside.wav").read_bytes())
    empty = silent.execute(ASRInput(audio_uri="local://clip.wav"))
    assert empty.asr_text == "" and empty.confidence == 0.0
    assert empty.degraded is False and empty.backend == "openai_compatible"

    failed = OpenAICompatibleASRAdapter(
        ASRNode(), settings, client=FakeASRClient(status_code=503)
    ).execute(ASRInput(audio_uri="local://clip.wav"))
    assert failed.degraded is True and failed.backend == "mock"
    assert failed.degradation_reason == "asr_http_status:503"
    assert failed.asr_text.startswith("第1场第1镜")

    missing = OpenAICompatibleASRAdapter(
        ASRNode(), _settings(tmp_path / "no-key", asr_api_key=None)
    ).run(ASRInput(audio_uri="local://clip.wav"))
    assert missing.degraded is True
    assert missing.degradation_reason == "missing_credentials:asr"

    not_found = OpenAICompatibleASRAdapter(ASRNode(), settings, client=FakeASRClient()).run(
        ASRInput(audio_uri="local://missing.wav")
    )
    assert not_found.degraded is True
    assert not_found.degradation_reason == "asr_audio_file_not_found"

    db = Database(settings.db_path)
    db.init_schema()
    nodes = build_media_nodes(
        LocalObjectStore(settings.object_dir), SqliteVectorStore(db), settings
    )
    assert isinstance(nodes["asr"], OpenAICompatibleASRAdapter)
