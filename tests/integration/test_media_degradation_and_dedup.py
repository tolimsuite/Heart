from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.capabilities.media.dedup.service import Deduplicator
from app.core.config.settings import Settings
from app.domain.ids import iso_now
from app.infrastructure.dedup.adapters import FallbackTextDeduper
from app.infrastructure.media.fingerprint import ProvenaAuditFingerprinter
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.memory_store import MemoryStore
from app.infrastructure.storage.object_store import LocalObjectStore
from app.infrastructure.vector.store import SqliteVectorStore
from app.core.main import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_queue_pipeline_exposes_degraded_media_events(tmp_path):
    settings = Settings(
        base_dir=PROJECT_ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        task_engine="queue",
        preprocess_backend="pyav",
        scene_backend="pyscenedetect",
        ocr_backend="paddleocr",
        asr_backend="faster_whisper",
        caption_backend="qwen_vl",
        summary_backend="llm",
        embedding_backend="clip",
        video_fingerprinter="provena_audit",
    )
    app = create_app(settings)
    client = TestClient(app)
    video = client.post(
        "/api/v1/videos", json={"uri": "mock://v2-2/queue/video.mp4"}
    ).json()
    submitted = client.post(
        "/api/v1/decompose-tasks",
        json={"video_id": video["video_id"], "idempotency_key": "v2-2-queue"},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "queued"
    task = app.state.container.task_engine.wait_for_task(
        submitted.json()["task_id"], timeout=5
    )
    assert task["status"] == "partial"
    output = task["output_json"]
    assert output["media_degraded"] is True
    assert output["media_degradations"]
    assert {
        "media_degraded",
        "media_degradations",
    }.issubset(output)
    audit = client.get(f"/api/v1/tasks/{submitted.json()['task_id']}/audit")
    assert audit.status_code == 200
    assert "media.backend.degraded" in [
        event["action"] for event in audit.json()["events"]
    ]
    app.state.container.task_engine.stop()
    client.close()


def test_provena_fingerprint_fallback_and_dedup_relation_fields(tmp_path):
    db = Database(tmp_path / "dedup.db")
    db.init_schema()
    store = MemoryStore(db)
    vector_store = SqliteVectorStore(db)
    fingerprinter = ProvenaAuditFingerprinter()
    first = fingerprinter.fingerprint("mock://v2-2/same.mp4")
    second = fingerprinter.fingerprint("mock://v2-2/same.mp4")
    assert first.degraded is True
    assert first.backend == "mock"
    assert first.requested_backend == "provena_audit"
    for video_id in ("video_first", "video_second"):
        db.execute(
            """
            INSERT INTO video_source
              (id, tenant_id, user_id, uri, status, metadata_json,
               fingerprint_json, created_at)
            VALUES (?, 'tenant_demo', 'user_demo', 'mock://same',
                    'ready', '{}', ?, ?)
            """,
            (video_id, json.dumps(first.model_dump()), iso_now()),
        )
    dedup = Deduplicator(
        db,
        vector_store,
        text_deduper=FallbackTextDeduper(),
        video_fingerprinter=fingerprinter,
        store=store,
    )
    decision = dedup.check_video_segment(
        second,
        "tenant_demo",
        exclude_video_id=None,
        source_id="memory_candidate_1",
    )
    assert decision.level == "video_segment"
    row = db.fetchone(
        "SELECT * FROM dedup_relation ORDER BY created_at DESC LIMIT 1"
    )
    assert row is not None
    assert row["dedup_level"] == "video_segment"
    assert row["time_offset_ms"] is not None
    assert row["source_segment_range"]
    assert row["target_segment_range"]
    assert row["decision"] in {"duplicate", "suspected_duplicate", "unique"}
