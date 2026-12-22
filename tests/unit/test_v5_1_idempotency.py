from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.contracts import GenerationTaskRequest
from app.capabilities.generation.orchestration.idempotency import IdempotencyService
from app.core.config.settings import Settings, get_settings
from app.domain.errors import GatewayError
from app.domain.ids import utc_now
from app.infrastructure.persistence.database import Database


class RecordingAudit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def log(self, action: str, **kwargs) -> str:
        self.rows.append({"action": action, **kwargs})
        return f"audit_{len(self.rows)}"


class RecordingMetrics:
    def __init__(self) -> None:
        self.names: list[str] = []

    def incr(self, name: str, value: float = 1.0, /, **labels) -> None:
        self.names.append(name)


def _settings(enabled: bool = True, ttl: int = 24) -> SimpleNamespace:
    return SimpleNamespace(idempotency_enabled=enabled, idempotency_ttl_hours=ttl)


def _database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "v5_1_idem.sqlite")
    db.init_schema()
    return db


def _payload(prompt: str = "雨夜上海街头的红色风衣女孩，原始提示词不得落库") -> GenerationTaskRequest:
    return GenerationTaskRequest(raw_prompt=prompt, project_id="project_v5", canvas_id="canvas_v5")


def _service(db: Database, settings=None, audit=None, metrics=None) -> IdempotencyService:
    return IdempotencyService(
        db=db,
        settings=settings or _settings(),
        audit=audit,
        metrics=metrics,
    )


def test_idempotency_key_validation() -> None:
    assert IdempotencyService.validate_key(None) is None
    assert IdempotencyService.validate_key("   ") is None
    assert IdempotencyService.validate_key("  order-1:A.b_c-2  ") == "order-1:A.b_c-2"
    assert IdempotencyService.validate_key("x" * 128) == "x" * 128
    for bad in ("has space", "x" * 129, "中文-key", "a/b", "k\nnext"):
        with pytest.raises(GatewayError) as excinfo:
            IdempotencyService.validate_key(bad)
        err = excinfo.value
        assert err.status_code == 422
        assert err.code == "validation_error"
        assert err.details.get("field") == "Idempotency-Key"
        assert bad not in json.dumps(err.to_dict(), ensure_ascii=False)


def test_fingerprint_is_canonical_and_request_sensitive() -> None:
    base = GenerationTaskRequest(
        raw_prompt="同一段提示词", options={"a": 1, "b": [2, 3]}, project_id="p1"
    )
    reordered = GenerationTaskRequest(
        raw_prompt="同一段提示词", options={"b": [2, 3], "a": 1}, project_id="p1"
    )
    changed_prompt = GenerationTaskRequest(
        raw_prompt="另一段提示词", options={"a": 1, "b": [2, 3]}, project_id="p1"
    )
    changed_project = GenerationTaskRequest(
        raw_prompt="同一段提示词", options={"a": 1, "b": [2, 3]}, project_id="p2"
    )
    fp = IdempotencyService.fingerprint(base)
    assert len(fp) == 64 and all(c in "0123456789abcdef" for c in fp)
    assert IdempotencyService.fingerprint(reordered) == fp
    assert IdempotencyService.fingerprint(changed_prompt) != fp
    assert IdempotencyService.fingerprint(changed_project) != fp


def test_settings_defaults_and_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        base_dir=Path("."),
        data_dir=Path("."),
        db_path=Path("x.db"),
        object_dir=Path("objects"),
        vector_path=Path("vectors.json"),
        harness_dir=Path("configs/harness"),
    )
    assert settings.idempotency_enabled is True
    assert settings.idempotency_ttl_hours == 24
    monkeypatch.setenv("MEMORY_GATEWAY_IDEMPOTENCY_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS", "2")
    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.idempotency_enabled is False
        assert parsed.idempotency_ttl_hours == 2
        monkeypatch.setenv("MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS", "999")
        get_settings.cache_clear()
        assert get_settings().idempotency_ttl_hours == 168
        monkeypatch.setenv("MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS", "0")
        get_settings.cache_clear()
        assert get_settings().idempotency_ttl_hours == 1
    finally:
        get_settings.cache_clear()


def test_first_execution_completes_record_then_replays_without_recalling(tmp_path: Path) -> None:
    db = _database(tmp_path)
    audit = RecordingAudit()
    metrics = RecordingMetrics()
    service = _service(db, audit=audit, metrics=metrics)
    payload = _payload()
    calls: list[int] = []

    def call():
        calls.append(1)
        return {"task_id": "task_first", "trace_id": "trace_first", "status": "succeeded"}

    first, replayed = service.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-1",
        payload=payload,
        call=call,
    )
    assert replayed is False
    assert first["task_id"] == "task_first"
    assert calls == [1]
    row = db.fetchone(
        "SELECT * FROM idempotency_record WHERE tenant_id = ? AND operation = ? AND idempotency_key = ?",
        ("tenant_a", "generation.create", "key-1"),
    )
    assert row is not None
    assert row["status"] == "completed"
    assert row["request_fingerprint"] == IdempotencyService.fingerprint(payload)
    assert row["task_id"] == "task_first"
    assert row["completed_at"]
    dumped = json.dumps(row, ensure_ascii=False)
    assert payload.raw_prompt not in dumped
    assert "雨夜上海街头" not in dumped
    assert json.loads(row["response_json"])["task_id"] == "task_first"

    # Identical retry replays the stored response and does not call the orchestrator again.
    second, replayed = service.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-1",
        payload=payload,
        call=call,
    )
    assert replayed is True
    assert second == first
    assert calls == [1]
    actions = [entry["action"] for entry in audit.rows]
    assert "idempotency.replay" in actions
    assert "idempotency.replay" in metrics.names
    audit_dump = json.dumps(audit.rows, ensure_ascii=False, default=str)
    assert payload.raw_prompt not in audit_dump


def test_same_key_with_different_fingerprint_is_rejected(tmp_path: Path) -> None:
    db = _database(tmp_path)
    audit = RecordingAudit()
    metrics = RecordingMetrics()
    service = _service(db, audit=audit, metrics=metrics)
    calls: list[int] = []

    def call():
        calls.append(1)
        return {"task_id": f"task_{len(calls)}"}

    service.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-conflict",
        payload=_payload("第一个提示词"),
        call=call,
    )
    with pytest.raises(GatewayError) as excinfo:
        service.execute(
            tenant_id="tenant_a",
            user_id="user_a",
            operation="generation.create",
            idempotency_key="key-conflict",
            payload=_payload("第二个提示词"),
            call=call,
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "idempotency_conflict"
    assert calls == [1]
    assert [e["action"] for e in audit.rows if e["action"] == "idempotency.conflict"]
    assert "idempotency.conflict" in metrics.names
    row = db.fetchone(
        "SELECT status, response_json FROM idempotency_record WHERE tenant_id = ? AND idempotency_key = ?",
        ("tenant_a", "key-conflict"),
    )
    assert row is not None and row["status"] == "completed"
    assert json.loads(row["response_json"]) == {"task_id": "task_1"}


def test_in_progress_record_is_rejected_without_second_call(tmp_path: Path) -> None:
    db = _database(tmp_path)
    service = _service(db)
    payload = _payload()
    db.execute(
        "INSERT INTO idempotency_record "
        "(tenant_id, operation, idempotency_key, request_fingerprint, status, created_at, expires_at) "
        "VALUES (?, ?, ?, ?, 'in_progress', ?, ?)",
        (
            "tenant_a",
            "generation.create",
            "key-progress",
            IdempotencyService.fingerprint(payload),
            utc_now().isoformat(timespec="milliseconds"),
            "2999-01-01T00:00:00.000+00:00",
        ),
    )
    calls: list[int] = []
    with pytest.raises(GatewayError) as excinfo:
        service.execute(
            tenant_id="tenant_a",
            user_id="user_a",
            operation="generation.create",
            idempotency_key="key-progress",
            payload=payload,
            call=lambda: calls.append(1),
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "idempotency_in_progress"
    assert calls == []


def test_failed_first_execution_aborts_claim_and_allows_same_key_retry(tmp_path: Path) -> None:
    db = _database(tmp_path)
    service = _service(db)
    payload = _payload()
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("orchestrator failed before response")
        return {"task_id": "task_retry_ok", "status": "succeeded"}

    kwargs = dict(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-abort",
        payload=payload,
    )
    with pytest.raises(RuntimeError):
        service.execute(call=flaky, **kwargs)
    assert db.fetchone(
        "SELECT * FROM idempotency_record WHERE tenant_id = ? AND idempotency_key = ?",
        ("tenant_a", "key-abort"),
    ) is None
    result, replayed = service.execute(call=flaky, **kwargs)
    assert replayed is False
    assert result["task_id"] == "task_retry_ok"
    assert attempts["n"] == 2


def test_expired_record_is_replaced_and_executes_again(tmp_path: Path) -> None:
    db = _database(tmp_path)
    service = _service(db, settings=_settings(ttl=2))
    payload = _payload()
    calls: list[int] = []

    def call():
        calls.append(1)
        return {"task_id": f"task_{len(calls)}", "status": "succeeded"}

    first, _ = service.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-expire",
        payload=payload,
        call=call,
    )
    assert first["task_id"] == "task_1"
    db.execute(
        "UPDATE idempotency_record SET expires_at = ? WHERE tenant_id = ? AND idempotency_key = ?",
        ("2000-01-01T00:00:00.000+00:00", "tenant_a", "key-expire"),
    )
    second, replayed = service.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-expire",
        payload=payload,
        call=call,
    )
    assert replayed is False
    assert second["task_id"] == "task_2"
    assert calls == [1, 1]
    row = db.fetchone(
        "SELECT response_json, expires_at, status FROM idempotency_record WHERE tenant_id = ? AND idempotency_key = ?",
        ("tenant_a", "key-expire"),
    )
    assert json.loads(row["response_json"])["task_id"] == "task_2"
    assert row["expires_at"] > "2026-01-01"
    assert row["status"] == "completed"




def test_stale_in_progress_claim_is_reclaimed(tmp_path: Path) -> None:
    db = _database(tmp_path)
    audit = RecordingAudit()
    metrics = RecordingMetrics()
    service = _service(db, audit=audit, metrics=metrics)
    payload = _payload()
    db.execute(
        "INSERT INTO idempotency_record "
        "(tenant_id, operation, idempotency_key, request_fingerprint, status, created_at, expires_at) "
        "VALUES (?, ?, ?, ?, 'in_progress', ?, ?)",
        (
            "tenant_a",
            "generation.create",
            "key-stale",
            IdempotencyService.fingerprint(payload),
            "2020-01-01T00:00:00.000+00:00",
            "2999-01-01T00:00:00.000+00:00",
        ),
    )
    calls: list[int] = []
    result, replayed = service.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="key-stale",
        payload=payload,
        call=lambda: calls.append(1) or {"task_id": "task_reclaimed", "status": "succeeded"},
    )
    assert replayed is False
    assert result["task_id"] == "task_reclaimed"
    assert calls == [1]
    row = db.fetchone(
        "SELECT status, completed_at FROM idempotency_record WHERE idempotency_key = ?",
        ("key-stale",),
    )
    assert row is not None and row["status"] == "completed" and row["completed_at"]


def test_disabled_switch_and_absent_key_execute_without_records(tmp_path: Path) -> None:
    db = _database(tmp_path)
    payload = _payload()
    calls: list[int] = []

    def call():
        calls.append(1)
        return {"task_id": f"task_{len(calls)}"}

    disabled = _service(db, settings=_settings(enabled=False))
    result, replayed = disabled.execute(
        tenant_id="tenant_a",
        user_id="user_a",
        operation="generation.create",
        idempotency_key="ignored-key",
        payload=payload,
        call=call,
    )
    assert replayed is False and result["task_id"] == "task_1"
    assert db.fetchone("SELECT COUNT(*) AS n FROM idempotency_record")["n"] == 0

    enabled = _service(db)
    for key in (None, "", "   "):
        _, replayed = enabled.execute(
            tenant_id="tenant_a",
            user_id="user_a",
            operation="generation.create",
            idempotency_key=key,
            payload=payload,
            call=call,
        )
        assert replayed is False
    assert calls == [1, 1, 1, 1]
    assert db.fetchone("SELECT COUNT(*) AS n FROM idempotency_record")["n"] == 0

    with pytest.raises(GatewayError) as excinfo:
        enabled.execute(
            tenant_id="tenant_a",
            user_id="user_a",
            operation="generation.create",
            idempotency_key="bad key with spaces",
            payload=payload,
            call=call,
        )
    assert excinfo.value.status_code == 422
    assert calls == [1, 1, 1, 1]


def test_tenants_and_operations_have_independent_idempotency_scopes(tmp_path: Path) -> None:
    db = _database(tmp_path)
    service = _service(db)
    payload = _payload()
    calls: list[str] = []

    def call_for(tenant: str):
        def _call():
            calls.append(tenant)
            return {"task_id": f"task_{tenant}"}

        return _call

    for tenant in ("tenant_a", "tenant_b", "tenant_a"):
        result, replayed = service.execute(
            tenant_id=tenant,
            user_id="user_a",
            operation="generation.create",
            idempotency_key="shared-key",
            payload=payload,
            call=call_for(tenant),
        )
        expected_replay = tenant == "tenant_a" and calls.count("tenant_a") == 1
        assert result["task_id"] == f"task_{tenant}"
        if tenant == "tenant_b":
            assert replayed is False and calls == ["tenant_a", "tenant_b"]
    assert calls == ["tenant_a", "tenant_b"]
    assert db.fetchone("SELECT COUNT(*) AS n FROM idempotency_record")["n"] == 2


def test_idempotency_record_schema_and_migration_contract(tmp_path: Path) -> None:
    db = _database(tmp_path)
    columns = {row["name"]: row for row in db.fetchall("PRAGMA table_info(idempotency_record)")}
    assert set(columns) == {
        "tenant_id", "operation", "idempotency_key", "request_fingerprint",
        "status", "response_json", "task_id", "created_at", "completed_at", "expires_at",
    }
    assert columns["status"]["notnull"] == 1 and columns["status"]["dflt_value"] == "'in_progress'"
    assert columns["response_json"]["notnull"] == 0
    assert columns["task_id"]["notnull"] == 0
    assert columns["completed_at"]["notnull"] == 0
    pk = [row["name"] for row in sorted(db.fetchall("PRAGMA table_info(idempotency_record)"), key=lambda r: r["pk"]) if row["pk"]]
    assert pk == ["tenant_id", "operation", "idempotency_key"]
    migration = Path(__file__).resolve().parents[2] / "migrations" / "011_v5_1_task_idempotency.sql"
    sql = migration.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS idempotency_record" in sql
    assert "DROP TABLE IF EXISTS idempotency_record" in sql
    assert "idx_idempotency_record_expires_at" in sql
