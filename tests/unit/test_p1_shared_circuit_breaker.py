from __future__ import annotations

from pathlib import Path

from app.capabilities.generation.routing.circuit_breaker import CircuitBreaker
from app.core.config.settings import Settings
from app.core.main import create_app
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def test_shared_circuit_breaker_transitions_are_visible_across_instances(tmp_path: Path) -> None:
    db = Database(tmp_path / "circuit.sqlite")
    db.init_schema()
    now = [1000.0]
    opened: list[str] = []
    breaker_a = CircuitBreaker(
        enabled=True, failure_threshold=2, cooldown_seconds=10,
        clock=lambda: now[0], state_db=db, on_open=lambda key, info: opened.append("a")
    )
    breaker_b = CircuitBreaker(
        enabled=True, failure_threshold=2, cooldown_seconds=10,
        clock=lambda: now[0], state_db=db, on_open=lambda key, info: opened.append("b")
    )
    key = "tencent:model-x"
    assert breaker_a.allow(key) == (True, "closed")
    breaker_a.record_failure(key, "provider_http_error")
    assert breaker_b.state(key) == "closed"
    assert breaker_b.allow(key) == (True, "closed")
    breaker_b.record_failure(key, "provider_http_error")
    assert opened == ["b"]
    assert breaker_a.allow(key) == (False, "open")
    assert breaker_b.state(key) == "open"
    snapshot = breaker_a.snapshot()
    assert snapshot["backend"] == "database"
    assert snapshot["circuits"][key]["state"] == "open"
    assert snapshot["circuits"][key]["failure_count"] == 2
    assert snapshot["circuits"][key]["last_failure_reason"] == "provider_http_error"

    # Cooldown/half-open transitions are persisted by the other replica.
    now[0] += 11
    assert breaker_b.allow(key) == (True, "half_open")
    assert breaker_a.state(key) == "half_open"
    breaker_b.record_success(key)
    assert breaker_a.allow(key) == (True, "closed")
    closed = breaker_a.snapshot()["circuits"][key]
    assert closed["state"] == "closed" and closed["failure_count"] == 0
    assert closed["success_count"] == 1

    # A failed half-open probe re-opens the shared circuit immediately.
    breaker_a.record_failure(key)
    if breaker_b.state(key) != "open":
        breaker_a.record_failure(key)
    assert breaker_b.state(key) == "open"
    now[0] += 11
    assert breaker_a.allow(key) == (True, "half_open")
    breaker_a.record_failure(key, "probe_failed")
    assert breaker_b.allow(key) == (False, "open")
    breaker_a.reset(key)
    assert breaker_b.snapshot()["circuits"] == {}


def test_container_uses_database_backend_when_shared_state_enabled(tmp_path: Path) -> None:
    data = tmp_path / "data"
    settings = Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "shared.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        circuit_breaker_enabled=True,
        circuit_breaker_shared_state=True,
        circuit_breaker_failure_threshold=2,
        circuit_breaker_cooldown_seconds=30,
    )
    app = create_app(settings)
    container = app.state.container
    assert container.circuit_breaker.snapshot()["backend"] == "database"
    key = "tencent:unit-shared-model"
    container.circuit_breaker.record_failure(key)
    container.circuit_breaker.record_failure(key)
    second_replica = CircuitBreaker(
        enabled=True, failure_threshold=2, cooldown_seconds=30,
        state_db=container.db,
    )
    assert second_replica.allow(key) == (False, "open")
    assert container.circuit_breaker.snapshot()["circuits"][key]["state"] == "open"
