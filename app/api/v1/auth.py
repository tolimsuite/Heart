"""BrainID OIDC login routes for the Heart admin backoffice."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.api.v1.deps import get_container
from app.core.brainid_oidc import SESSION_COOKIE_NAME
from app.domain.errors import GatewayError

router = APIRouter(tags=["auth"])


@router.get("/auth/brainid/login", name="brainid_login")
def brainid_login(request: Request, container=Depends(get_container)):
    settings = container.settings
    redirect_uri = settings.brainid_oidc_redirect_uri or str(request.url_for("brainid_callback"))
    return RedirectResponse(container.brainid_oidc.build_login_url(redirect_uri), status_code=302)


@router.get("/auth/brainid/callback", name="brainid_callback")
def brainid_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    container=Depends(get_container),
):
    if error:
        raise GatewayError(
            "BrainID authentication was rejected",
            code="brainid_oidc_denied",
            status_code=403,
            details={"error": error, "description": error_description or ""},
        )
    settings = container.settings
    redirect_uri = settings.brainid_oidc_redirect_uri or str(request.url_for("brainid_callback"))
    session = container.brainid_oidc.complete_login(code, state, redirect_uri)
    response = RedirectResponse(settings.brainid_oidc_success_redirect_uri or "/", status_code=302)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session["access_token"],
        max_age=max(60, int(settings.admin_session_ttl_seconds)),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )
    return response


@router.post("/auth/logout")
def brainid_logout(request: Request, container=Depends(get_container)):
    try:
        logout_url = container.brainid_oidc.build_logout_url(
            request.cookies.get(SESSION_COOKIE_NAME)
        )
    except GatewayError:
        logout_url = "/login"
    response = JSONResponse({"ok": True, "logout_url": logout_url})
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response


@router.get("/auth/session")
def brainid_session_status(request: Request, container=Depends(get_container)):
    claims = container.brainid_oidc.verify_session(
        request.cookies.get(SESSION_COOKIE_NAME)
    )
    response = JSONResponse({"authenticated": claims is not None})
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/logout/connect/back-channel/heart-local",
    name="brainid_backchannel_logout",
)
@router.post(
    "/logout/connect/back-channel/heart-local/",
    name="brainid_backchannel_logout_slash",
    include_in_schema=False,
)
async def brainid_backchannel_logout(
    request: Request, container=Depends(get_container)
):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/jwt":
        raise GatewayError(
            "BrainID back-channel logout token is invalid",
            code="brainid_logout_invalid",
            status_code=400,
        )
    body = await request.body()
    if not body or len(body) > 16_384:
        raise GatewayError(
            "BrainID back-channel logout token is invalid",
            code="brainid_logout_invalid",
            status_code=400,
        )
    try:
        token = body.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise GatewayError(
            "BrainID back-channel logout token is invalid",
            code="brainid_logout_invalid",
            status_code=400,
        ) from exc
    container.brainid_oidc.process_backchannel_logout(token)
    return Response(status_code=200, headers={"Cache-Control": "no-store"})
