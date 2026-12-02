"""Pure ASGI Least-Privilege RBAC & Double-Submit CSRF Middleware (ADR-24)."""

from http.cookies import SimpleCookie
import json
from typing import Any

from dashboard.services.admin_config_service import get_admin_config_service
from dashboard.services.auth_service import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    Role,
    get_auth_service,
)

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

EXEMPT_EXACT_PATHS = frozenset({
    "/",
    "/favicon.ico",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/hub-exchange",
})

EXEMPT_PREFIXES = ("/static/", "/crops/")

ADMIN_GET_EXACT_PATHS = frozenset({
    "/api/admin/config",
    "/api/backup/export",
})

ADMIN_GET_PREFIXES = ("/api/admin/",)


def _decode_headers(scope: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_k, raw_v in scope.get("headers", ()):
        headers[raw_k.decode("latin-1").lower()] = raw_v.decode("latin-1")
    return headers


def _parse_cookies(cookie_header: str) -> dict[str, str]:
    if not cookie_header:
        return {}
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return {}
    return {k: morsel.value for k, morsel in jar.items()}


def _is_exempt_path(path: str) -> bool:
    if path in EXEMPT_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in EXEMPT_PREFIXES)


def _is_admin_get_path(path: str) -> bool:
    if path in ADMIN_GET_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in ADMIN_GET_PREFIXES)


async def _send_json_error(send: Any, status_code: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status_code,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


def _evaluate_policy(
    method: str,
    path: str,
    ctx: Any,
    cookies: dict[str, str],
    headers: dict[str, str],
    auth_cfg: dict[str, Any],
    auth_svc: Any,
) -> tuple[int, dict[str, Any]] | None:
    """Return (status_code, error_payload) when blocked, or None when allowed."""
    if method == "OPTIONS" or _is_exempt_path(path):
        return None
    if ctx.auth_error:
        return 401, {"detail": ctx.auth_error, "role": ctx.role.value}
    if method in MUTATING_METHODS:
        if ctx.role != Role.ADMIN:
            return 403, {
                "detail": "Admin privileges required for mutating operation",
                "role": ctx.role.value,
                "auth_mode": ctx.auth_mode,
            }
        if ctx.auth_method == "session" and not auth_svc.verify_csrf(
            cookies.get(CSRF_COOKIE_NAME), headers.get(CSRF_HEADER_NAME)
        ):
            return 403, {"detail": "Invalid or missing CSRF token"}
        return None
    if _is_admin_get_path(path) and ctx.role != Role.ADMIN:
        return 403, {
            "detail": "Admin privileges required",
            "role": ctx.role.value,
            "auth_mode": ctx.auth_mode,
        }
    if bool(auth_cfg.get("require_login_for_view", False)) and path.startswith("/api/") and not ctx.authenticated:
        return 401, {"detail": "Authentication required for view access"}
    return None


class RbacAuthMiddleware:
    """Pure ASGI middleware enforcing ADMIN on mutations/admin GETs and CSRF on cookie writes."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        headers = _decode_headers(scope)
        cookies = _parse_cookies(headers.get("cookie", ""))
        auth_cfg = get_admin_config_service().get_settings().get("auth", {})
        auth_svc = get_auth_service()
        ctx = auth_svc.authenticate_request(
            headers,
            cookies,
            hub_delegation_enabled=bool(auth_cfg.get("hub_delegation_enabled", True)),
        )
        scope.setdefault("state", {})["auth"] = ctx

        denied = _evaluate_policy(method, path, ctx, cookies, headers, auth_cfg, auth_svc)
        if denied is not None:
            await _send_json_error(send, denied[0], denied[1])
            return
        await self.app(scope, receive, send)
