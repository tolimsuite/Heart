from __future__ import annotations

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "雨夜上海街头，红色风衣女孩，5秒，16:9"
RICH_MEMORY = (
    "项目设定：麒麟计划的主角是穿红色风衣的女孩，"
    "故事发生在雨夜上海街头，视觉风格是电影感霓虹，属于租户A私有项目设定。"
)


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_event_envelope_publish_and_tenant_isolation(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        generated = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": PROMPT}
        ).json()
        assert generated["status"] == "succeeded"
        events = client.get("/api/v1/events").json()
        assert events["count"] >= 4
        types = {item["event_type"] for item in events["items"]}
        assert {"task.created", "task.running", "task.succeeded", "generation.completed"}.issubset(types)
        # quality fail path and review required
        failed = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "options": {"simulation_mode": "quality_fail"}},
        ).json()
        assert failed["status"] == "failed_quality_gate"
        failed_events = client.get(
            "/api/v1/events", params={"task_id": failed["task_id"]}
        ).json()
        failed_types = {item["event_type"] for item in failed_events["items"]}
        assert "generation.quality_failed" in failed_types
        assert "task.failed" in failed_types
        assert "quality.review.required" in failed_types

        first = events["items"][0]
        expected_fields = {
            "event_id", "event_type", "event_version", "tenant_id", "user_id",
            "project_id", "canvas_id", "task_id", "trace_id", "timestamp",
            "payload", "idempotency_key", "source",
        }
        assert expected_fields.issubset(first.keys())
        assert first["event_version"] == "1"
        assert first["tenant_id"] == "tenant_demo"
        all_dump = json.dumps(events, ensure_ascii=False)
        assert "raw_prompt" not in all_dump
        assert PROMPT not in all_dump
        # other tenant cannot see events
        assert client.get(
            "/api/v1/events", headers={"X-Tenant-Id": "tenant_other"}
        ).json()["count"] == 0

        # memory and dedup events expose only summaries
        memory = client.post(
            "/api/v1/memory/write",
            json={"content": RICH_MEMORY, "scope": "project"},
        ).json()
        assert memory["written"] is True
        duplicate = client.post(
            "/api/v1/memory/write",
            json={"content": RICH_MEMORY, "scope": "project"},
        ).json()
        relation_id = (duplicate.get("dedup") or {}).get("relation_id")
        assert relation_id
        event_types = {
            item["event_type"]
            for item in client.get("/api/v1/events").json()["items"]
        }
        assert "memory.written" in event_types
        assert "dedup.suspected" in event_types
        client.post(
            "/api/v1/dedup/review",
            json={"relation_id": relation_id, "decision": "keep"},
        )
        assert "dedup.reviewed" in {
            item["event_type"] for item in client.get("/api/v1/events").json()["items"]
        }


def test_event_consumer_idempotency_dlq_replay(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                webhook_max_retries=1,
                webhook_retry_backoff_ms=0,
                dlq_enabled=True,
            )
        )
    ) as client:
        bus = client.app.state.container.event_bus
        state = {"fail": True, "calls": 0, "ok_calls": 0}

        def failing_handler(event):
            state["calls"] += 1
            if state["fail"]:
                raise RuntimeError("simulated consumer failure")
            return {"handled": event["event_id"]}

        def ok_handler(event):
            state["ok_calls"] += 1
            return {"ok": True}

        bus.subscribe("test.fail", "failing_consumer", failing_handler)
        bus.subscribe("test.ok", "ok_consumer", ok_handler)
        event = bus.publish(
            "test.fail",
            tenant_id="tenant_demo",
            trace_id="trace_fail",
            payload={"x": 1},
        )
        assert event is not None
        assert state["calls"] == 2  # max_retries=1 => initial + one retry
        dlq = client.get("/api/v1/events/dlq").json()
        assert dlq["count"] == 1
        item = dlq["items"][0]
        assert item["consumer_name"] == "failing_consumer"
        assert item["trace_id"] == "trace_fail"
        assert item["attempts"] == 2
        assert client.get(
            "/api/v1/events/dlq", headers={"X-Tenant-Id": "tenant_b"}
        ).json()["count"] == 0
        assert client.post(
            f"/api/v1/events/dlq/{item['id']}/replay",
            headers={"X-Tenant-Id": "tenant_b"},
        ).status_code == 404

        # replay succeeds after fixing the handler
        state["fail"] = False
        replay = client.post(f"/api/v1/events/dlq/{item['id']}/replay")
        assert replay.status_code == 200, replay.text
        assert replay.json()["status"] == "replayed"
        assert replay.json()["success"] is True
        assert state["calls"] == 3
        assert client.get(
            "/api/v1/events/dlq", params={"status": "open"}
        ).json()["count"] == 0

        # processed consumer is idempotent on duplicate dispatch
        ok_event = bus.publish("test.ok", tenant_id="tenant_demo", payload={"n": 1})
        assert ok_event is not None
        assert state["ok_calls"] == 1
        result = bus.dispatch_event(ok_event["event_id"])
        assert result["consumer_results"][0]["status"] == "duplicate_skipped"
        assert state["ok_calls"] == 1
        # receipt is unique per consumer/event
        receipts = client.app.state.container.db.fetchall(
            "SELECT * FROM event_consumer_receipt WHERE consumer_name = 'ok_consumer'"
        )
        assert len(receipts) == 1
        assert receipts[0]["status"] == "processed"


def test_broker_missing_config_falls_back_local_degraded(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                event_bus_backend="redis",
                redis_url=None,
            )
        )
    ) as client:
        health = client.get("/health").json()
        status = health["backends"]["event_bus"]
        assert status["requested"] == "redis"
        assert status["effective"] == "local"
        assert status["degraded"] is True
        assert status["reason"] == "missing_config:redis"
        bus = client.app.state.container.event_bus
        event = bus.publish("test.local", tenant_id="tenant_demo", payload={"ok": True})
        assert event is not None
        assert client.get("/api/v1/events").json()["count"] >= 1
        audit = client.app.state.container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'event_bus.degraded'"
        )
        assert audit
        assert bus.info()["degraded"] is True


class _CallbackHandler(BaseHTTPRequestHandler):
    records: list[dict] = []
    fail_remaining: dict[str, int] = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        _CallbackHandler.records.append(
            {
                "path": self.path,
                "body": body,
                "headers": {k: v for k, v in self.headers.items()},
            }
        )
        remaining = _CallbackHandler.fail_remaining.get(self.path, 0)
        if remaining > 0:
            _CallbackHandler.fail_remaining[self.path] = remaining - 1
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"fail")
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    def log_message(self, *args):
        return


def test_webhook_hmac_delivery_retry_dlq_and_secret_not_leaked(tmp_path: Path) -> None:
    _CallbackHandler.records = []
    _CallbackHandler.fail_remaining = {"/retryme": 2}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    secret = "unit-webhook-secret-xyz"
    try:
        with TestClient(
            create_app(
                _settings(
                    tmp_path,
                    webhook_enabled=True,
                    webhook_signing_secret=secret,
                    webhook_timeout_ms=1000,
                    webhook_max_retries=1,
                    webhook_retry_backoff_ms=0,
                    dlq_enabled=True,
                )
            )
        ) as client:
            sub_ok = client.post(
                "/api/v1/webhooks/subscriptions",
                json={
                    "url": f"http://127.0.0.1:{port}/ok",
                    "event_types": ["memory.written"],
                    "secret_ref": "env:MY_WEBHOOK_SECRET",
                },
            )
            assert sub_ok.status_code == 200, sub_ok.text
            sub_ok_body = sub_ok.json()
            sub_retry = client.post(
                "/api/v1/webhooks/subscriptions",
                json={
                    "url": f"http://127.0.0.1:{port}/retryme",
                    "event_types": ["memory.written"],
                },
            ).json()
            listings = client.get("/api/v1/webhooks/subscriptions").json()
            assert listings["count"] == 2
            assert secret not in json.dumps(listings)
            db = client.app.state.container.db
            rows = db.fetchall("SELECT * FROM webhook_subscription")
            assert secret not in json.dumps([dict(row) for row in rows])
            assert sub_ok_body["secret_ref"] == "env:MY_WEBHOOK_SECRET"

            memory = client.post(
                "/api/v1/memory/write",
                json={"content": RICH_MEMORY, "scope": "project"},
            ).json()
            assert memory["written"] is True
            assert len(_CallbackHandler.records) >= 3  # ok 1 + retryme 2 failed attempts
            records_ok = [item for item in _CallbackHandler.records if item["path"] == "/ok"]
            assert records_ok
            signed = records_ok[0]
            body = signed["body"]
            headers = signed["headers"]
            timestamp = headers["X-Memory-Gateway-Timestamp"]
            signature = headers["X-Memory-Gateway-Signature"]
            expected = "sha256=" + hmac.new(
                secret.encode("utf-8"),
                timestamp.encode("ascii") + b"." + body,
                hashlib.sha256,
            ).hexdigest()
            assert signature == expected
            assert headers["X-Memory-Gateway-Event-Id"]
            event_body = json.loads(body.decode("utf-8"))
            assert event_body["event_type"] == "memory.written"
            assert event_body["tenant_id"] == "tenant_demo"
            assert secret not in body.decode("utf-8")
            assert RICH_MEMORY not in body.decode("utf-8")

            deliveries = client.get("/api/v1/webhooks/deliveries").json()
            assert deliveries["count"] == 2
            by_sub = {item["subscription_id"]: item for item in deliveries["items"]}
            assert by_sub[sub_ok_body["id"]]["status"] == "success"
            retry_delivery = by_sub[sub_retry["id"]]
            assert retry_delivery["status"] == "dlq"
            assert retry_delivery["attempts"] == 2
            assert retry_delivery["signature_present"] is True

            # tenant isolation for deliveries and subscriptions
            assert client.get(
                "/api/v1/webhooks/deliveries", headers={"X-Tenant-Id": "tenant_b"}
            ).json()["count"] == 0
            assert client.get(
                "/api/v1/webhooks/subscriptions", headers={"X-Tenant-Id": "tenant_b"}
            ).json()["count"] == 0

            dlq = client.get("/api/v1/events/dlq").json()
            assert any(item["consumer_name"] == f"webhook:{sub_retry['id']}" for item in dlq["items"])
            # manual delivery retry succeeds after the stub stops failing
            retried = client.post(
                f"/api/v1/webhooks/deliveries/{retry_delivery['id']}/retry"
            )
            assert retried.status_code == 200, retried.text
            assert retried.json()["status"] == "success"
            assert retried.json()["attempts"] == 3
            dlq_after = client.get("/api/v1/events/dlq").json()
            assert any(
                item["consumer_name"] == f"webhook:{sub_retry['id']}"
                and item["status"] == "replayed"
                for item in dlq_after["items"]
            )
            # delete subscription hides it and tenant B cannot delete
            assert client.delete(
                f"/api/v1/webhooks/subscriptions/{sub_ok_body['id']}",
                headers={"X-Tenant-Id": "tenant_b"},
            ).status_code == 404
            assert client.delete(
                f"/api/v1/webhooks/subscriptions/{sub_ok_body['id']}"
            ).status_code == 200
            assert client.get("/api/v1/webhooks/subscriptions").json()["count"] == 1

            audits = db.fetchall("SELECT detail_json FROM audit_log")
            assert secret not in json.dumps([dict(row) for row in audits])
    finally:
        server.shutdown()
        server.server_close()


def test_canvas_sync_switch_and_task_status(tmp_path: Path) -> None:
    # default off: no canvas records or node_status events
    with TestClient(create_app(_settings(tmp_path / "off"))) as client:
        generated = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": PROMPT}
        ).json()
        assert generated["status"] == "succeeded"
        assert client.get("/api/v1/canvas/canvas_demo/task-status").json()["count"] == 0
        assert all(
            item["event_type"] != "canvas.node.status"
            for item in client.get("/api/v1/events").json()["items"]
        )

    # enabled: lifecycle events map to upserted canvas node status + node event
    with TestClient(
        create_app(_settings(tmp_path / "on", canvas_sync_enabled=True))
    ) as client:
        generated = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": PROMPT}
        ).json()
        assert generated["status"] == "succeeded"
        status = client.get("/api/v1/canvas/canvas_demo/task-status").json()
        assert status["count"] == 1
        item = status["items"][0]
        assert item["task_id"] == generated["task_id"]
        assert item["node_id"] == generated["task_id"]
        assert item["status"] == "succeeded"
        assert item["node_status"] == "succeeded"
        assert status["tenant_id"] == "tenant_demo"
        # other tenant cannot see this canvas status
        assert client.get(
            "/api/v1/canvas/canvas_demo/task-status",
            headers={"X-Tenant-Id": "tenant_b"},
        ).json()["count"] == 0
        events = client.get("/api/v1/events").json()["items"]
        node_events = [e for e in events if e["event_type"] == "canvas.node.status"]
        assert node_events
        assert "succeeded" in {
            e["payload"].get("node_status") for e in node_events
        }
        assert any(e["payload"].get("node_status") == "running" for e in node_events)
        assert any(
            e["event_type"] == "canvas.node.status" and e["canvas_id"] == "canvas_demo"
            for e in events
        )
