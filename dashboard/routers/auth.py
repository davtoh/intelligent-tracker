"""Authentication & RBAC Session API Router (ADR-24)."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from dashboard.services.admin_config_service import get_admin_config_service
from dashboard.services.auth_middleware import is_same_origin_request
from dashboard.services.auth_service import (
    CSRF_COOKIE_NAME,
    Role,
    SESSION_COOKIE_NAME,
    VIEW_STEPDOWN_COOKIE_NAME,
    get_auth_service,
    normalize_role_value,
    resolve_auth_mode,
    verify_hub_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    password: str
    username: str = "admin"


class HubExchangeRequest(BaseModel):
    token: str | None = None


def _session_ttl_seconds() -> int:
    auth_cfg = get_admin_config_service().get_settings().get("auth", {})
    return max(3600, int(auth_cfg.get("session_ttl_hours", 12)) * 3600)


def _issue_session_cookies(response: Response, subject: str, role: Role, request: Request) -> str:
    auth_svc = get_auth_service()
    ttl_s = _session_ttl_seconds()
    session_token = auth_svc.create_session_token(subject, role=role, ttl_s=ttl_s)
    csrf_token = auth_svc.generate_csrf_token()
    is_https = request.url.scheme == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        max_age=ttl_s,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=ttl_s,
        httponly=False,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return csrf_token


@router.get("/status")
async def auth_status(request: Request) -> dict[str, Any]:
    """Return current caller RBAC role, auth mode, and configuration flags."""
    auth_svc = get_auth_service()
    ctx = getattr(request.state, "auth", None)
    if ctx is None:
        ctx = auth_svc.authenticate_request(request.headers, request.cookies)
    auth_cfg = get_admin_config_service().get_settings().get("auth", {})
    data = ctx.to_dict()
    data["admin_password_configured"] = auth_svc.is_admin_password_configured()
    data["hub_delegation_enabled"] = bool(auth_cfg.get("hub_delegation_enabled", True))
    data["require_login_for_view"] = bool(auth_cfg.get("require_login_for_view", False))
    return data


@router.post("/login")
async def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    """Verify local admin password and set HttpOnly session + double-submit CSRF cookies."""
    auth_svc = get_auth_service()
    if not auth_svc.verify_admin_password(payload.password):
        raise HTTPException(status_code=401, detail="Invalid admin credentials")
    subject = payload.username.strip() or "admin"
    csrf_token = _issue_session_cookies(response, subject, Role.ADMIN, request)
    response.delete_cookie(VIEW_STEPDOWN_COOKIE_NAME, path="/")
    return {"status": "ok", "role": Role.ADMIN.value, "subject": subject, "csrf_token": csrf_token}


@router.post("/logout")
async def auth_logout(request: Request, response: Response) -> dict[str, Any]:
    """Clear local admin session and CSRF cookies (and set VIEW step-down in superuser mode)."""
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    if resolve_auth_mode() == "superuser":
        ttl_s = _session_ttl_seconds()
        stepdown_token = get_auth_service().create_view_stepdown_token(ttl_s=ttl_s)
        response.set_cookie(
            key=VIEW_STEPDOWN_COOKIE_NAME,
            value=stepdown_token,
            max_age=ttl_s,
            httponly=True,
            samesite="lax",
            secure=(request.url.scheme == "https"),
            path="/",
        )
    else:
        response.delete_cookie(VIEW_STEPDOWN_COOKIE_NAME, path="/")
    return {"status": "ok", "role": Role.VIEW.value}


@router.post("/resume-superuser")
async def auth_resume_superuser(request: Request, response: Response) -> dict[str, Any]:
    """Clear VIEW step-down cookie to resume ADMIN role in superuser mode."""
    if resolve_auth_mode() != "superuser":
        raise HTTPException(status_code=403, detail="Superuser mode is not active")
    if not is_same_origin_request(request.headers):
        raise HTTPException(status_code=403, detail="Cross-origin superuser resume rejected")
    ctx = getattr(request.state, "auth", None)
    if ctx is None:
        ctx = get_auth_service().authenticate_request(request.headers, request.cookies)
    if ctx.auth_method != "view_stepdown":
        raise HTTPException(status_code=403, detail="Superuser resume requires an active VIEW step-down session")
    response.delete_cookie(VIEW_STEPDOWN_COOKIE_NAME, path="/")
    return {
        "status": "ok",
        "role": Role.ADMIN.value,
        "subject": "superuser",
        "auth_method": "superuser",
        "auth_mode": "superuser",
    }


@router.post("/hub-exchange")
async def auth_hub_exchange(
    request: Request,
    response: Response,
    payload: HubExchangeRequest | None = None,
) -> dict[str, Any]:
    """Exchange a valid Enterprise Hub HMAC-SHA256 token for a local session + CSRF cookie."""
    auth_cfg = get_admin_config_service().get_settings().get("auth", {})
    if not bool(auth_cfg.get("hub_delegation_enabled", True)):
        raise HTTPException(status_code=403, detail="Enterprise Hub delegation is disabled")
    raw_token = payload.token if (payload and payload.token) else None
    if not raw_token:
        raw_token = request.headers.get("x-hub-auth", "").strip()
    if not raw_token:
        auth_hdr = request.headers.get("authorization", "").strip()
        if auth_hdr.lower().startswith("bearer "):
            raw_token = auth_hdr[7:].strip()
    verified = verify_hub_token(raw_token)
    if verified is None:
        raise HTTPException(status_code=401, detail="Invalid or expired Enterprise Hub token")
    role = Role(verified["role"])
    csrf_token = _issue_session_cookies(response, verified["sub"], role, request)
    response.delete_cookie(VIEW_STEPDOWN_COOKIE_NAME, path="/")
    return {
        "status": "ok",
        "role": normalize_role_value(role),
        "subject": verified["sub"],
        "csrf_token": csrf_token,
    }
