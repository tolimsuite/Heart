from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.api.v1.deps import get_container

router = APIRouter(tags=["upstream-relay"])
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


async def _relay(request: Request, route_key: str, upstream_path: str, container) -> StreamingResponse:
    response = await container.upstream_relay.forward(
        route_key=route_key,
        method=request.method,
        upstream_path=upstream_path,
        query_string=request.url.query,
        headers=request.headers,
        body=await request.body(),
    )
    return StreamingResponse(
        response.body,
        status_code=response.status_code,
        headers=response.headers,
        background=BackgroundTask(response.close),
    )


async def relay_route_root(
    route_key: str,
    request: Request,
    container=Depends(get_container),
) -> StreamingResponse:
    return await _relay(request, route_key, "", container)


async def relay_route(
    route_key: str,
    upstream_path: str,
    request: Request,
    container=Depends(get_container),
) -> StreamingResponse:
    return await _relay(request, route_key, upstream_path, container)


for _method in _METHODS:
    router.add_api_route(
        "/upstream/{route_key}",
        relay_route_root,
        methods=[_method],
        name=f"upstream_relay_root_{_method.lower()}",
    )
    router.add_api_route(
        "/upstream/{route_key}/{upstream_path:path}",
        relay_route,
        methods=[_method],
        name=f"upstream_relay_{_method.lower()}",
    )
