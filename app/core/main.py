from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.api.security_middleware import SecurityContextMiddleware
from app.api.v1 import admin, compliance, eval, events, generation, knowledge_graph, memory, models, policies, provider_callbacks, quality, storage, tasks, upstream, versions, video
from app.core.container import build_container
from app.core.config.settings import Settings, get_settings
from app.core.config.preflight import evaluate_production_preflight, is_production_profile
from app.domain.errors import GatewayError
from app.core.observability.logging import configure_structured_logging
from app.core.observability.prometheus import render_prometheus
from app.core.observability.snapshot import build_metrics_payload


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if is_production_profile(settings.profile):
        preflight = evaluate_production_preflight(settings)
        if not preflight.ok:
            codes = ", ".join(finding.code for finding in preflight.errors)
            raise RuntimeError(f"production preflight failed: {codes}")
    configure_structured_logging()
    container = build_container(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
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

    @app.exception_handler(GatewayError)
    async def gateway_exception_handler(_: Request, exc: GatewayError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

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
    app.include_router(admin.router, prefix=prefix)
    app.include_router(events.router, prefix=prefix)
    app.include_router(compliance.router, prefix=prefix)
    app.include_router(policies.router, prefix=prefix)
    app.include_router(storage.router, prefix=prefix)
    app.include_router(knowledge_graph.router, prefix=prefix)
    return app


app = create_app()
