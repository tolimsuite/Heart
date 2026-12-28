from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.api.security_middleware import SecurityContextMiddleware
from app.api.v1 import admin, auth, compliance, eval, events, generation, knowledge_graph, maintenance, memory, models, policies, provider_callbacks, quality, storage, tasks, upstream, versions, video
from app.core.container import build_container
from app.core.config.settings import Settings, get_settings
from app.core.config.preflight import (
    evaluate_production_preflight,
    evaluate_production_readiness,
    is_production_profile,
)
from app.domain.errors import GatewayError
from app.core.observability.logging import configure_structured_logging
from app.core.observability.prometheus import render_prometheus
from app.core.observability.snapshot import build_metrics_payload
from app.core.observability.tracing import TraceContextMiddleware
from app.capabilities.governance.health.readiness import ReadinessService


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if is_production_profile(settings.profile):
        preflight = evaluate_production_preflight(settings)
        if not preflight.ok:
            codes = ", ".join(finding.code for finding in preflight.errors)
            raise RuntimeError(f"production preflight failed: {codes}")
        if bool(getattr(settings, "production_readiness_strict", False)):
            readiness = evaluate_production_readiness(settings)
            if not readiness.ok:
                codes = ", ".join(finding.code for finding in readiness.errors)
                raise RuntimeError(f"production readiness failed: {codes}")
    configure_structured_logging()
    container = build_container(settings)
    readiness_service = ReadinessService(container)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        outbox_worker = getattr(container, "outbox_worker", None)
        if outbox_worker is not None:
            outbox_worker.start()
        scheduler_worker = (
            getattr(container, "scheduler_worker", None)
            if bool(getattr(settings, "scheduler_enabled", False))
            else None
        )
        if scheduler_worker is not None:
            scheduler_worker.start()
        webhook_worker = (
            getattr(container, "webhook_delivery_worker", None)
            if bool(getattr(settings, "webhook_async_delivery_enabled", False))
            else None
        )
        if webhook_worker is not None:
            webhook_worker.start()
        try:
            yield
        finally:
            if webhook_worker is not None:
                webhook_worker.stop()
            if scheduler_worker is not None:
                scheduler_worker.stop()
            if outbox_worker is not None:
                outbox_worker.stop()
            engine = container.task_engine
            stop = getattr(engine, "stop", None)
            if callable(stop):
                stop()

    app = FastAPI(
        title="Memory-Enhanced AI Orchestration Gateway",
        version="1.0.0",
        description=(
            "V1 minimum runnable memory gateway: generation loop and video "
            "recursive decomposition loop."
        ),
        lifespan=lifespan,
    )
    app.state.container = container
    app.add_middleware(SecurityContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(TraceContextMiddleware)

    @app.exception_handler(GatewayError)
    async def gateway_exception_handler(_: Request, exc: GatewayError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def request_validation_exception_handler(
        _: Request, exc: RequestValidationError
    ):
        errors = []
        for error in exc.errors():
            path = ".".join(
                str(part)
                for part in error.get("loc", ())
                if str(part) not in {"body", "query", "path"}
            )
            if not path:
                path = "body"
            message = str(error.get("msg") or "invalid value")
            if message.startswith("Value error, "):
                message = message[len("Value error, ") :]
            errors.append(
                {
                    "path": path,
                    "message": message,
                    "code": str(error.get("type") or "invalid"),
                }
            )
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "request validation failed",
                    "details": {
                        "valid": False,
                        "mode": "request",
                        "errors": errors,
                        "error_count": len(errors),
                    },
                }
            },
        )

    @app.get("/health")
    def health():
        backends = {
            name: status.as_dict()
            for name, status in container.backend_status.all().items()
        }
        return {
            "status": "ok",
            "service": "heart",
            "version": "1.0.0",
            "tables": len(container.db.table_names()),
            "degraded": any(item["degraded"] for item in backends.values()),
            "backends": backends,
            "metrics": container.metrics.snapshot(),
            "circuit_breaker": container.circuit_breaker.snapshot(),
            "model_routing": {
                "enabled": bool(container.settings.model_routing_enabled),
                "strategy": container.settings.model_routing_strategy,
                "quota_enforcement_enabled": bool(
                    container.settings.quota_enforcement_enabled
                ),
                "harness_grayscale_enabled": bool(
                    container.settings.harness_grayscale_enabled
                ),
            },
        }

    @app.get("/health/ready")
    def health_ready():
        payload = readiness_service.check()
        if payload["status"] != "ready":
            return JSONResponse(status_code=503, content=payload)
        return payload

    @app.get("/metrics")
    def metrics(format: str = "json"):
        payload = build_metrics_payload(container)
        if str(format).strip().casefold() in {"prometheus", "prom"}:
            return Response(
                content=render_prometheus(payload),
                media_type="text/plain; version=0.0.4; charset=utf-8",
            )
        return payload

    @app.get("/alerts")
    def alerts():
        return build_metrics_payload(container).get("alerts", {})


    app.include_router(auth.router)

    prefix = "/api/v1"
    app.include_router(generation.router, prefix=prefix)
    app.include_router(video.router, prefix=prefix)
    app.include_router(memory.router, prefix=prefix)
    app.include_router(tasks.router, prefix=prefix)
    app.include_router(provider_callbacks.router, prefix=prefix)
    app.include_router(quality.router, prefix=prefix)
    app.include_router(models.router, prefix=prefix)
    app.include_router(upstream.router, prefix=prefix)
    app.include_router(versions.router, prefix=prefix)
    app.include_router(eval.router, prefix=prefix)
    app.include_router(events.router, prefix=prefix)
    app.include_router(compliance.router, prefix=prefix)
    app.include_router(policies.router, prefix=prefix)
    app.include_router(storage.router, prefix=prefix)
    app.include_router(knowledge_graph.router, prefix=prefix)
    app.include_router(maintenance.router, prefix=prefix)
    app.include_router(admin.router, prefix=prefix)
    return app


app = create_app()
