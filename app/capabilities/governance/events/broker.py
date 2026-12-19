"""V4-2 optional broker publisher with lazy imports and local fallback."""

from __future__ import annotations

import asyncio
import importlib
import json
from typing import Any, Mapping


class EventBrokerPublisher:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.requested = (
            str(getattr(settings, "event_bus_backend", "local") or "local")
            .strip()
            .casefold()
        )
        self.backend = "local"
        self.available = self.requested in {"", "local"}
        self.degraded = False
        self.degradation_reason: str | None = None
        self._client = None
        if self.requested not in {"", "local"}:
            self._configure()

    def _degrade(self, reason: str) -> None:
        self.degraded = True
        self.degradation_reason = reason[:200]
        self.available = False
        self.backend = "local"

    def _configure(self) -> None:
        if self.requested == "redis":
            if not getattr(self.settings, "redis_url", None):
                self._degrade("missing_config:redis")
                return
            try:
                redis = importlib.import_module("redis")
                self._client = redis.from_url(
                    str(self.settings.redis_url),
                    socket_timeout=1.0,
                    socket_connect_timeout=1.0,
                    decode_responses=True,
                )
                self.backend = "redis"
                self.available = True
            except Exception as exc:
                self._degrade(f"broker_unavailable:redis:{type(exc).__name__}")
        elif self.requested == "kafka":
            if not getattr(self.settings, "kafka_bootstrap_servers", None):
                self._degrade("missing_config:kafka")
                return
            try:
                importlib.import_module("kafka")
                self.backend = "kafka"
                self.available = True
            except Exception as exc:
                self._degrade(f"broker_unavailable:kafka:{type(exc).__name__}")
        elif self.requested == "rabbitmq":
            if not getattr(self.settings, "rabbitmq_url", None):
                self._degrade("missing_config:rabbitmq")
                return
            try:
                importlib.import_module("pika")
                self.backend = "rabbitmq"
                self.available = True
            except Exception as exc:
                self._degrade(f"broker_unavailable:rabbitmq:{type(exc).__name__}")
        elif self.requested == "nats":
            if not getattr(self.settings, "nats_url", None):
                self._degrade("missing_config:nats")
                return
            try:
                importlib.import_module("nats")
                self.backend = "nats"
                self.available = True
            except Exception as exc:
                self._degrade(f"broker_unavailable:nats:{type(exc).__name__}")
        else:
            self._degrade(f"unsupported_event_bus_backend:{self.requested}")

    def publish(self, envelope: Mapping[str, Any]) -> tuple[bool, str | None]:
        if not self.available:
            return False, self.degradation_reason
        text = json.dumps(dict(envelope), ensure_ascii=False, default=str)
        try:
            if self.backend == "redis":
                self._client.publish("memory_gateway.events", text)
                return True, None
            if self.backend == "kafka":
                kafka = importlib.import_module("kafka")
                producer = kafka.KafkaProducer(
                    bootstrap_servers=str(
                        getattr(self.settings, "kafka_bootstrap_servers", "")
                    ),
                    request_timeout_ms=1000,
                    api_version_auto_timeout_ms=1000,
                )
                try:
                    producer.send("memory_gateway.events", value=text.encode("utf-8"))
                    producer.flush(timeout=1)
                finally:
                    try:
                        producer.close(timeout=1)
                    except Exception:
                        pass
                return True, None
            if self.backend == "rabbitmq":
                pika = importlib.import_module("pika")
                connection = pika.BlockingConnection(
                    pika.URLParameters(
                        str(getattr(self.settings, "rabbitmq_url", ""))
                    )
                )
                try:
                    channel = connection.channel()
                    channel.queue_declare(
                        queue="memory_gateway.events", durable=True
                    )
                    channel.basic_publish(
                        exchange="",
                        routing_key="memory_gateway.events",
                        body=text.encode("utf-8"),
                        properties=pika.BasicProperties(
                            content_type="application/json",
                            delivery_mode=2,
                        ),
                    )
                finally:
                    try:
                        connection.close()
                    except Exception:
                        pass
                return True, None
            if self.backend == "nats":
                nats = importlib.import_module("nats")

                async def _publish() -> None:
                    connection = await asyncio.wait_for(
                        nats.connect(
                            servers=str(getattr(self.settings, "nats_url", ""))
                        ),
                        timeout=1.0,
                    )
                    try:
                        await connection.publish(
                            "memory_gateway.events", text.encode("utf-8")
                        )
                        await connection.flush()
                    finally:
                        await connection.close()

                asyncio.run(_publish())
                return True, None
        except Exception as exc:
            self._degrade(f"broker_publish_failed:{self.backend}:{type(exc).__name__}")
            return False, self.degradation_reason
        return False, "broker_unknown"

    def status(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "effective": self.backend,
            "degraded": self.degraded,
            "reason": self.degradation_reason,
        }


__all__ = ["EventBrokerPublisher"]
