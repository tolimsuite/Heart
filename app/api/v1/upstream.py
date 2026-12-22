from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.api.v1.deps import get_container, get_identity

router = APIRouter(tags=["upstream-relay"])
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


def _textual_content_type(headers: object) -> bool:
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return False
    value = str(getter("content-type") or getter("Content-Type") or "").casefold()
    return value.startswith("text/") or value.startswith("application/json") or value.startswith("application/x-ndjson")


async def _moderated_stream(body, service, *, tenant_id: str, user_id: str):
    tail = ""
    try:
        async for chunk in body:
            if isinstance(chunk, bytes):
                text = chunk.decode("utf-8", "ignore")
            else:
                text = str(chunk or "")
            window = tail + text
            verdict = service.moderate_chunks(
                [window],
                tenant_id=tenant_id,
                user_id=user_id,
                chunk_type="upstream_stream",
            )
            if not verdict.get("allowed", True):
                break
            tail = window[-256:]
            yield chunk
    finally:
        aclose = getattr(body, "aclose", None)
        if callable(aclose):
            await aclose()


async def _relay(request: Request, route_key: str, upstream_path: str, container) -> StreamingResponse:
    response = await container.upstream_relay.forward(
        route_key=route_key,
        method=request.method,
        upstream_path=upstream_path,
        query_string=request.url.query,
        headers=request.headers,
        body=await request.body(),
    )
    body = response.body
    if (
        bool(getattr(container.stream_moderation_service, "enabled", False))
        and _textual_content_type(response.headers)
    ):
        identity = get_identity(request)
        body = _moderated_stream(
            body,
            container.stream_moderation_service,
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
        )
    return StreamingResponse(
        body,
        status_code=response.status_code,
        headers=response.headers,
        background=BackgroundTask(response.close),
    )


async def relay_route(
    relay_path: str,
    request: Request,
    container=Depends(get_container),
) -> StreamingResponse:
    route_key, upstream_path = container.upstream_relay.split_relay_path(relay_path)
    return await _relay(request, route_key, upstream_path, container)


for _method in _METHODS:
    router.add_api_route(
        "/upstream/{relay_path:path}",
        relay_route,
        methods=[_method],
        name=f"upstream_relay_{_method.lower()}",
    )
