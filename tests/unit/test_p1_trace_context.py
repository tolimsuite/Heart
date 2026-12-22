from __future__ import annotations

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.capabilities.generation.orchestration.generation_jobs import GenerationJobService
from app.core.config.settings import Settings
from app.core.main import create_app
from app.core.observability import tracing


ROOT = Path(__file__).resolve().parents[2]


def _app(tmp_path: Path):
    data = tmp_path / "data"
    return create_app(
        Settings(
            base_dir=ROOT,
            data_dir=data,
            db_path=data / "trace.sqlite",
            object_dir=data / "objects",
            vector_path=data / "vectors.json",
            harness_dir=ROOT / "configs" / "harness",
        )
    )


def test_traceparent_validation_and_child_spans() -> None:
    trace_id = "a" * 32
    parent_span = "b" * 16
    header = tracing.format_traceparent(trace_id, parent_span)
    assert tracing.parse_traceparent(header) == (trace_id, parent_span, "01")
    assert tracing.parse_traceparent("00-" + "0" * 32 + "-" + parent_span + "-01") is None
    assert tracing.parse_traceparent("00-" + trace_id + "-" + "0" * 16 + "-01") is None
    assert tracing.parse_traceparent("garbage") is None

    with tracing.bind_trace_context("trace_worker_A"):
        expected = hashlib.sha256(b"trace_worker_A").hexdigest()[:32]
        first = tracing.parse_traceparent(tracing.current_traceparent())
        assert first is not None and first[0] == expected and first[2] == "01"
        child_one = tracing.parse_traceparent(tracing.outgoing_traceparent())
        child_two = tracing.parse_traceparent(tracing.outgoing_traceparent())
        assert child_one and child_two
        assert child_one[0] == child_two[0] == expected
        assert child_one[1] != child_two[1]
        assert child_one[1] != first[1]
        headers = tracing.outgoing_trace_headers()
        assert headers["traceparent"].startswith("00-" + expected + "-")
    assert tracing.current_traceparent() is None
    assert tracing.outgoing_traceparent() is None


def test_http_middleware_continues_or_generates_trace_context(tmp_path: Path) -> None:
    app = _app(tmp_path)
    trace_id = "1" * 32
    parent_span = "2" * 16
    with TestClient(app) as client:
        continued = client.get(
            "/health",
            headers={
                "traceparent": f"00-{trace_id}-{parent_span}-01",
                "tracestate": "vendor=value",
            },
        )
        assert continued.status_code == 200
        response_parent = continued.headers["traceparent"]
        parsed = tracing.parse_traceparent(response_parent)
        assert parsed is not None
        assert parsed[0] == trace_id and parsed[2] == "01"
        assert parsed[1] != parent_span
        assert continued.headers["x-trace-id"] == trace_id

        generated = client.get("/health", headers={"traceparent": "not-valid"})
        assert generated.status_code == 200
        generated_id = generated.headers["x-trace-id"]
        assert re.fullmatch(r"[0-9a-f]{32}", generated_id)
        assert set(generated_id) != {"0"}
        assert generated_id != trace_id
        assert generated.headers["traceparent"].startswith("00-" + generated_id + "-")


def test_worker_binds_trace_for_provider_calls_and_resets(tmp_path: Path) -> None:
    captured: dict[str, str | None] = {}

    class FakeOrchestrator:
        def run_generation(self, request, *, task_id: str, trace_id: str, managed_task: bool):
            captured["parent"] = tracing.current_traceparent()
            captured["trace_id"] = tracing.current_trace_id()
            assert managed_task is True
            return {"task_id": task_id, "trace_id": trace_id, "status": "succeeded"}

    service = GenerationJobService(
        task_repository=SimpleNamespace(db=None),
        task_engine=None,
        orchestrator=FakeOrchestrator(),
        settings=None,
    )
    task = {
        "id": "task_trace_worker_1",
        "tenant_id": "tenant_demo",
        "trace_id": "trace_worker_ctx",
        "attempts": 0,
    }
    payload = {
        "trace_id": "trace_worker_ctx",
        "request": {
            "tenant_id": "tenant_demo",
            "user_id": "user_demo",
            "raw_prompt": "trace propagation test",
            "product": "seedance_mock",
        },
    }
    result = service.run_durable_job(task, payload)
    assert result["status"] == "succeeded"
    expected = hashlib.sha256(b"trace_worker_ctx").hexdigest()[:32]
    parsed = tracing.parse_traceparent(captured["parent"])
    assert parsed is not None and parsed[0] == expected and parsed[2] == "01"
    assert captured["trace_id"] == expected
    assert tracing.current_traceparent() is None
