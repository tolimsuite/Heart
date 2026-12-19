"""BrainID OIDC login routes for the Heart admin backoffice."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse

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
def brainid_logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response
