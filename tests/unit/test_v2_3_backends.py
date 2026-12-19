from __future__ import annotations

import json
from pathlib import Path

from app.core.config.settings import Settings
from app.core.container import build_container
from app.domain.models.memory import MemoryItem
from app.infrastructure.cache.redis_cache import FallbackCache, InMemoryCache, build_cache
from app.infrastructure.memory.mem0_backend import Mem0Backend
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.memory_store import MemoryStore
from app.infrastructure.persistence.postgres import PostgresDatabase, translate_sql
from app.infrastructure.storage.object_store import (
    FallbackObjectStore,
    LocalObjectStore,
    S3ObjectStore,
)
from app.infrastructure.vector.pgvector import PgVectorStore
from app.infrastructure.vector.store import SqliteVectorStore


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=Path(__file__).resolve().parents[2] / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_v2_3_settings_defaults_are_local(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.profile == "local"
    assert settings.memory_backend == "local"
    assert settings.vector_backend == "sqlite"
    assert settings.object_store == "local"
    assert settings.db_url is None
    assert settings.redis_url is None
    assert settings.mem0_base_url is None
    assert settings.minio_endpoint is None
    assert settings.s3_endpoint is None


def test_postgres_sql_translation_is_backward_compatible() -> None:
    translated = translate_sql(
        "SELECT * FROM user WHERE id = ? AND status = 'ok?'"
    )
    assert translated == (
        'SELECT * FROM "user" WHERE id = %s AND status = \'ok?\''
    )
    assert "ON CONFLICT DO NOTHING" in translate_sql(
        "INSERT OR IGNORE INTO task_run (id) VALUES (?)"
    )
    replace = translate_sql(
        "INSERT OR REPLACE INTO generation_task "
        "(task_id, status, created_at) VALUES (?, ?, datetime('now'))"
    )
    assert "ON CONFLICT (task_id) DO UPDATE SET" in replace
    assert "CURRENT_TIMESTAMP" in replace


class _FakePgCursor:
    rowcount = 1

    def __init__(self, rows: list[dict] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakePgConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.committed = False

    def execute(self, sql: str, params=()):
        self.calls.append((sql, tuple(params)))
        if "information_schema.columns" in sql:
            return _FakePgCursor([{"name": "id"}, {"name": "content"}])
        return _FakePgCursor()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_postgres_database_adapter_initializes_and_translates(tmp_path: Path) -> None:
    schema = tmp_path / "schema.sql"
    schema.write_text("CREATE TABLE sample (id TEXT);", encoding="utf-8")
    connection = _FakePgConnection()
    db = PostgresDatabase(
        "postgresql://example/test",
        schema_path=schema,
        connect_factory=lambda url, timeout: connection,
    )
    db.init_schema()
    assert connection.committed is True
    assert any("CREATE TABLE sample" in sql for sql, _ in connection.calls)

    db.execute(
        "INSERT OR IGNORE INTO task_run (id, tenant_id) VALUES (?, ?)",
        ("task_1", "tenant_demo"),
    )
    sql, params = connection.calls[-1]
    assert "ON CONFLICT DO NOTHING" in sql
    assert params == ("task_1", "tenant_demo")

    columns = db.fetchall("PRAGMA table_info(memory_item)")
    assert [item["name"] for item in columns] == ["id", "content"]


class _FakeDb:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params=(), *, conn=None) -> int:
        self.calls.append((sql, tuple(params)))
        return 1

    def fetchall(self, sql: str, params=()) -> list[dict]:
        self.calls.append((sql, tuple(params)))
        return list(self.rows)


def test_pgvector_filter_search_supports_scope_and_time_range() -> None:
    rows = [
        {
            "id": "mem_1",
            "text": "red coat in rainy shanghai",
            "metadata_json": json.dumps(
                {"tenant_id": "tenant_demo", "project_id": "project_demo"}
            ),
        }
    ]
    db = _FakeDb(rows)
    store = PgVectorStore(db, dimensions=96)  # type: ignore[arg-type]
    hits = store.filter_search(
        {
            "tenant_id": "tenant_demo",
            "project_id": "project_demo",
            "canvas_id": "canvas_demo",
            "memory_type": "project_memory",
            "time_range": {
                "start": "2026-01-01T00:00:00+00:00",
                "end": "2026-12-31T23:59:59+00:00",
            },
        },
        top_k=10,
    )
    assert [hit.item_id for hit in hits] == ["mem_1"]
    sql, params = db.calls[-1]
    for column in ("tenant_id", "project_id", "canvas_id", "memory_type"):
        assert f"{column} = ?" in sql
    assert "updated_at >= ?" in sql
    assert "updated_at <= ?" in sql
    assert "2026-01-01T00:00:00+00:00" in params
    assert "2026-12-31T23:59:59+00:00" in params


def test_pgvector_upsert_uses_pgvector_column() -> None:
    db = _FakeDb()
    store = PgVectorStore(db, dimensions=8)  # type: ignore[arg-type]
    store.upsert("mem_1", "hello", {"tenant_id": "tenant_demo"})
    sql, params = db.calls[-1]
    assert "embedding" in sql
    assert "?::vector" in sql
    assert isinstance(params[8], str) and params[8].startswith("[")


class _FakeMem0Response:
    status_code = 200

    def json(self) -> dict:
        return {}


class _FakeMem0Client:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.fail:
            raise RuntimeError("mem0 unavailable")
        return _FakeMem0Response()


def _memory(tenant: str = "tenant_demo", user: str = "user_demo") -> MemoryItem:
    return MemoryItem(
        id="mem_v2_3",
        tenant_id=tenant,
        user_id=user,
        project_id="project_demo",
        canvas_id="canvas_demo",
        memory_type="project_memory",
        title="雨夜设定",
        content="项目设定：雨夜上海街头，红色风衣女孩撑伞。",
    )


def _mem0_fixture(tmp_path: Path):
    db = Database(tmp_path / "mem0.sqlite")
    db.init_schema()
    store = MemoryStore(db)
    vector_store = SqliteVectorStore(db)
    return store, vector_store


def test_mem0_backend_five_methods_contract(tmp_path: Path) -> None:
    store, vector_store = _mem0_fixture(tmp_path)
    client = _FakeMem0Client()
    backend = Mem0Backend(
        "http://mem0.local",
        "test-key",
        store=store,
        vector_store=vector_store,
        client=client,
    )
    memory = backend.add(_memory())
    assert memory.id == "mem_v2_3"
    assert backend.get(memory.id) is not None

    updated = backend.update(memory.id, "项目设定：雨夜上海街头，蓝色风衣女孩。")
    assert "蓝色风衣" in updated.content
    assert backend.search(
        "雨夜 上海 风衣", {"tenant_id": "tenant_demo", "user_id": "user_demo"}, 5
    )
    forgotten = backend.delete(memory.id)
    assert forgotten.status == "forgotten"
    assert {call[0] for call in client.calls} == {"POST", "PATCH", "DELETE"}


def test_mem0_backend_falls_back_to_local_and_reports_degraded(tmp_path: Path) -> None:
    store, vector_store = _mem0_fixture(tmp_path)
    backend = Mem0Backend(
        "http://mem0.local",
        "test-key",
        store=store,
        vector_store=vector_store,
        client=_FakeMem0Client(fail=True),
    )
    memory = backend.add(_memory())
    assert memory.id == "mem_v2_3"
    assert backend.get(memory.id) is not None
    assert backend.degraded is True
    assert backend.degradation_reason


def test_mem0_backend_without_credentials_is_local(tmp_path: Path) -> None:
    store, vector_store = _mem0_fixture(tmp_path)
    backend = Mem0Backend(
        None,
        None,
        store=store,
        vector_store=vector_store,
    )
    memory = backend.add(_memory())
    assert backend.degraded is True
    assert backend.degradation_reason == "missing_credentials:mem0"
    assert memory.id == "mem_v2_3"


class _FakeS3Body:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data


class _FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str):
        self.objects[(Bucket, Key)] = Body

    def get_object(self, *, Bucket: str, Key: str):
        return {"Body": _FakeS3Body(self.objects[(Bucket, Key)])}

    def head_object(self, *, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise KeyError("missing")
        return {}


def test_s3_object_store_contract(tmp_path: Path) -> None:
    client = _FakeS3Client()
    store = S3ObjectStore(
        "http://minio:9000",
        "access",
        "secret",
        "bucket",
        client=client,
    )
    uri = store.put_bytes("a/b.json", b"hello", "application/json")
    assert uri == "s3://bucket/a/b.json"
    assert store.read_bytes(uri) == b"hello"
    assert store.exists(uri) is True
    assert store.exists("s3://bucket/missing") is False


class _FailingObjectStore(LocalObjectStore):
    def put_bytes(self, key: str, data: bytes, content_type: str = "") -> str:
        raise RuntimeError("object store unavailable")

    def read_bytes(self, uri: str) -> bytes:
        raise RuntimeError("object store unavailable")

    def exists(self, uri: str) -> bool:
        raise RuntimeError("object store unavailable")


def test_object_store_falls_back_to_local(tmp_path: Path) -> None:
    fallback = LocalObjectStore(tmp_path / "objects")
    store = FallbackObjectStore(_FailingObjectStore(tmp_path / "bad"), fallback)
    uri = store.put_bytes("x.txt", b"fallback")
    assert store.read_bytes(uri) == b"fallback"
    assert store.exists(uri) is True
    assert store.degraded is True


class _FailingCache:
    def get(self, key: str):
        raise RuntimeError("redis unavailable")

    def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        raise RuntimeError("redis unavailable")

    def delete(self, key: str) -> None:
        raise RuntimeError("redis unavailable")

    def exists(self, key: str) -> bool:
        raise RuntimeError("redis unavailable")

    def get_json(self, key: str):
        raise RuntimeError("redis unavailable")

    def set_json(self, key: str, value, ttl_seconds: int | None = None) -> None:
        raise RuntimeError("redis unavailable")

    def incr(self, key: str, amount: int = 1, ttl_seconds: int | None = None) -> int:
        raise RuntimeError("redis unavailable")

    def enqueue(self, queue_name: str, payload: str) -> int:
        raise RuntimeError("redis unavailable")

    def dequeue(self, queue_name: str, timeout_seconds: int = 0):
        raise RuntimeError("redis unavailable")


def test_redis_fallback_to_memory_cache(tmp_path: Path) -> None:
    settings = _settings(tmp_path, redis_url="redis://127.0.0.1:1/0")
    cache = build_cache(settings)
    assert getattr(cache, "degraded", False) is True
    cache.set("k", "v")
    assert cache.get("k") == "v"
    assert cache.get("missing") is None
    assert cache.enqueue("queue", "job") == 1
    assert cache.dequeue("queue") == "job"


def test_fallback_cache_marks_degraded() -> None:
    cache = FallbackCache(_FailingCache(), InMemoryCache())
    cache.set("k", "v")
    assert cache.get("k") == "v"
    assert cache.degraded is True


def test_container_defaults_keep_local_types(tmp_path: Path) -> None:
    container = build_container(_settings(tmp_path))
    assert type(container.db).__name__ == "Database"
    assert type(container.vector_store).__name__ == "SqliteVectorStore"
    assert type(container.object_store).__name__ == "LocalObjectStore"
    assert type(container.memory_backend).__name__ == "LocalMemoryBackend"
    assert not container.backend_status.degraded()


def test_container_falls_back_when_v2_dependencies_unconfigured(
    tmp_path: Path,
) -> None:
    container = build_container(
        _settings(
            tmp_path,
            profile="v2",
            db_url="postgresql://127.0.0.1:1/memory_gateway",
            memory_backend="mem0",
            vector_backend="pgvector",
            object_store="minio",
        )
    )
    status = container.backend_status.all()
    assert status["database"].degraded is True
    assert status["memory_backend"].degraded is True
    assert status["vector_store"].degraded is True
    assert status["object_store"].degraded is True
    assert type(container.db).__name__ == "Database"
