"""Fail-closed RBAC AuthService: PBKDF2 admin login, session/CSRF cookies, and Hub HMAC (ADR-24)."""

import base64
from dataclasses import dataclass
from enum import Enum
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Mapping

SESSION_COOKIE_NAME = "it_session"
CSRF_COOKIE_NAME = "it_csrf"
VIEW_STEPDOWN_COOKIE_NAME = "it_view_stepdown"
CSRF_HEADER_NAME = "x-csrf-token"
HUB_ISSUER = "enterprise-hub"
PBKDF2_ITERATIONS = 260_000
DEFAULT_SESSION_TTL_S = 12 * 3600

_EPHEMERAL_SESSION_SECRET = secrets.token_hex(32)


class Role(str, Enum):
    """Least-privilege RBAC roles for dashboard and API access."""

    VIEW = "VIEW"
    ADMIN = "ADMIN"


def normalize_role_value(role: Role | str) -> str:
    """Return canonical uppercase role string from a Role enum or raw string."""
    raw = getattr(role, "value", role)
    return str(raw).strip().upper()


@dataclass(frozen=True)
class AuthContext:
    """Resolved authentication & authorization context for a single HTTP request."""

    role: Role
    subject: str
    auth_method: str
    auth_mode: str
    authenticated: bool
    auth_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role.value,
            "subject": self.subject,
            "auth_method": self.auth_method,
            "auth_mode": self.auth_mode,
            "authenticated": self.authenticated,
        }


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(part: str) -> bytes:
    padding = "=" * (-len(part) % 4)
    return base64.urlsafe_b64decode((part + padding).encode("ascii"))


def resolve_auth_mode() -> str:
    """Resolve active auth mode from IT_AUTH_MODE env; fail closed to 'enforce'."""
    raw = os.getenv("IT_AUTH_MODE", "enforce").strip().lower()
    return "superuser" if raw == "superuser" else "enforce"


def hash_password(
    password: str,
    *,
    salt_hex: str | None = None,
    iterations: int = PBKDF2_ITERATIONS,
) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256."""
    if not password:
        raise ValueError("Password must not be empty")
    salt_bytes = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, int(iterations))
    return f"pbkdf2_sha256${int(iterations)}${salt_bytes.hex()}${dk.hex()}"


def verify_password(password: str, encoded_hash: str) -> bool:
    """Verify a plaintext password against a PBKDF2-HMAC-SHA256 encoded hash."""
    if not password or not encoded_hash:
        return False
    parts = encoded_hash.strip().split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt_bytes = bytes.fromhex(parts[2])
        expected_dk = bytes.fromhex(parts[3])
    except ValueError:
        return False
    if iterations < 10_000:
        return False
    actual_dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations)
    return hmac.compare_digest(actual_dk, expected_dk)


def sign_hub_token(
    subject: str,
    role: Role | str,
    secret: str,
    *,
    ttl_s: int = 300,
    issuer: str = HUB_ISSUER,
    now: float | None = None,
) -> str:
    """Create an Enterprise Hub HMAC-SHA256 delegated token (<b64url(json)>.<hex_hmac>)."""
    if not secret:
        raise ValueError("TRACKER_SHARED_SECRET is required to sign Hub tokens")
    role_val = role.value if isinstance(role, Role) else str(role).upper()
    if role_val not in (Role.VIEW.value, Role.ADMIN.value):
        raise ValueError(f"Unsupported role '{role_val}'")
    issued_at = int(time.time() if now is None else now)
    payload = {"sub": str(subject), "role": role_val, "iss": issuer, "exp": issued_at + max(1, int(ttl_s))}
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig_hex = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig_hex}"


def verify_hub_token(
    token: str | None,
    *,
    secret: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Verify an Enterprise Hub HMAC-SHA256 delegated token using constant-time comparison."""
    resolved_secret = os.getenv("TRACKER_SHARED_SECRET", "").strip() if secret is None else secret.strip()
    if not resolved_secret or not token or "." not in token:
        return None
    try:
        payload_b64, sig_hex = token.strip().split(".", 1)
        expected_hex = hmac.new(
            resolved_secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_hex, sig_hex.lower()):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("iss") != HUB_ISSUER:
        return None
    role_val = str(payload.get("role", "")).upper()
    if role_val not in (Role.VIEW.value, Role.ADMIN.value):
        return None
    sub = str(payload.get("sub", "")).strip()
    if not sub or "exp" not in payload:
        return None
    now_ts = time.time() if now is None else float(now)
    try:
        if float(payload["exp"]) < now_ts:
            return None
    except (TypeError, ValueError):
        return None
    return {"sub": sub, "role": role_val, "iss": HUB_ISSUER, "exp": float(payload["exp"])}


def _extract_hub_token(headers: Mapping[str, str]) -> str | None:
    lowered = {k.lower(): v for k, v in headers.items()}
    x_hub = lowered.get("x-hub-auth", "").strip()
    if x_hub:
        return x_hub
    auth_hdr = lowered.get("authorization", "").strip()
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return None


class AuthService:
    """Stateless fail-closed RBAC & session/CSRF token authority."""

    def get_session_secret(self) -> str:
        env_secret = os.getenv("TRACKER_SESSION_SECRET", "").strip()
        return env_secret if env_secret else _EPHEMERAL_SESSION_SECRET

    def is_admin_password_configured(self) -> bool:
        return bool(
            os.getenv("TRACKER_ADMIN_PASSWORD_HASH", "").strip()
            or os.getenv("TRACKER_ADMIN_PASSWORD", "").strip()
        )

    def verify_admin_password(self, password: str) -> bool:
        """Verify local admin password against TRACKER_ADMIN_PASSWORD_HASH or TRACKER_ADMIN_PASSWORD."""
        if not password:
            return False
        pw_hash = os.getenv("TRACKER_ADMIN_PASSWORD_HASH", "").strip()
        if pw_hash:
            return verify_password(password, pw_hash)
        plain = os.getenv("TRACKER_ADMIN_PASSWORD", "").strip()
        if not plain:
            return False
        digest_a = hashlib.sha256(password.encode("utf-8")).digest()
        digest_b = hashlib.sha256(plain.encode("utf-8")).digest()
        return hmac.compare_digest(digest_a, digest_b)

    def create_session_token(
        self,
        subject: str,
        *,
        role: Role | str = Role.ADMIN,
        ttl_s: int = DEFAULT_SESSION_TTL_S,
        now: float | None = None,
    ) -> str:
        """Sign an HMAC-SHA256 session cookie token."""
        issued_at = int(time.time() if now is None else now)
        role_value = normalize_role_value(role)
        payload = {"sub": str(subject), "role": role_value, "exp": issued_at + max(60, int(ttl_s))}
        payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        sig = hmac.new(
            self.get_session_secret().encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return f"{payload_b64}.{_b64url_encode(sig)}"

    def verify_session_token(self, token: str | None, *, now: float | None = None) -> dict[str, Any] | None:
        """Verify an HMAC-SHA256 session cookie token and expiration."""
        if not token or "." not in token:
            return None
        try:
            payload_b64, sig_b64 = token.strip().split(".", 1)
            expected = hmac.new(
                self.get_session_secret().encode("utf-8"),
                payload_b64.encode("ascii"),
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
                return None
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict) or "exp" not in payload:
            return None
        role_val = str(payload.get("role", "")).upper()
        if role_val not in (Role.VIEW.value, Role.ADMIN.value):
            return None
        now_ts = time.time() if now is None else float(now)
        try:
            exp_ts = float(payload["exp"])
        except (TypeError, ValueError):
            return None
        if exp_ts < now_ts:
            return None
        return {"sub": str(payload.get("sub", "admin")), "role": role_val, "exp": exp_ts}

    def generate_csrf_token(self) -> str:
        return secrets.token_urlsafe(24)

    def verify_csrf(self, cookie_token: str | None, header_token: str | None) -> bool:
        """Constant-time double-submit CSRF cookie vs header check."""
        c_val = (cookie_token or "").strip()
        h_val = (header_token or "").strip()
        if not c_val or not h_val:
            return False
        return hmac.compare_digest(c_val, h_val)

    def create_view_stepdown_token(
        self,
        *,
        ttl_s: int = DEFAULT_SESSION_TTL_S,
        now: float | None = None,
    ) -> str:
        """Sign an HMAC-SHA256 cookie token that steps down superuser mode to VIEW."""
        issued_at = int(time.time() if now is None else now)
        payload = {"scope": "view_stepdown", "exp": issued_at + max(60, int(ttl_s))}
        payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        sig = hmac.new(
            self.get_session_secret().encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return f"{payload_b64}.{_b64url_encode(sig)}"

    def verify_view_stepdown_token(self, token: str | None, *, now: float | None = None) -> bool:
        """Verify an HMAC-SHA256 superuser VIEW step-down cookie token."""
        if not token or "." not in token:
            return False
        try:
            payload_b64, sig_b64 = token.strip().split(".", 1)
            expected = hmac.new(
                self.get_session_secret().encode("utf-8"),
                payload_b64.encode("ascii"),
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
                return False
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
            if not isinstance(payload, dict) or payload.get("scope") != "view_stepdown":
                return False
            now_ts = time.time() if now is None else float(now)
            return float(payload["exp"]) >= now_ts
        except Exception:
            return False

    def authenticate_request(
        self,
        headers: Mapping[str, str],
        cookies: Mapping[str, str],
        *,
        hub_delegation_enabled: bool = True,
    ) -> AuthContext:
        """Resolve request RBAC identity (step-down -> superuser -> Hub HMAC -> session -> VIEW)."""
        mode = resolve_auth_mode()
        stepdown_active = self.verify_view_stepdown_token(cookies.get(VIEW_STEPDOWN_COOKIE_NAME))
        if mode == "superuser" and not stepdown_active:
            return AuthContext(Role.ADMIN, "superuser", "superuser", "superuser", True)

        hub_token = _extract_hub_token(headers)
        if hub_token is not None:
            if not hub_delegation_enabled:
                return AuthContext(
                    Role.VIEW, "invalid", "invalid_hub_token", mode, False,
                    auth_error="Enterprise Hub delegation is disabled",
                )
            payload = verify_hub_token(hub_token)
            if payload is None:
                return AuthContext(
                    Role.VIEW, "invalid", "invalid_hub_token", mode, False,
                    auth_error="Invalid or expired Enterprise Hub token",
                )
            return AuthContext(Role(payload["role"]), payload["sub"], "hub_token", mode, True)

        session_payload = self.verify_session_token(cookies.get(SESSION_COOKIE_NAME))
        if session_payload is not None:
            return AuthContext(Role(session_payload["role"]), session_payload["sub"], "session", mode, True)

        auth_method = "view_stepdown" if stepdown_active else "anonymous"
        return AuthContext(Role.VIEW, "anonymous", auth_method, mode, False)


_default_auth_service = AuthService()


def get_auth_service() -> AuthService:
    """Return the process-wide AuthService singleton."""
    return _default_auth_service
