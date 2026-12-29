"""Local secret store keeping camera passwords out of ``configs/cameras.json`` and API payloads."""

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from intelligent_tracker.video.uri_redaction import (
    MASKED_PASSWORD,
    expand_env_tokens,
    extract_uri_credentials,
    has_embedded_password,
    has_plaintext_password,
    inject_uri_credentials,
    is_env_token,
    is_masked_password,
    is_network_uri,
    redact_source_uri,
)

logger = logging.getLogger("intelligent_tracker.camera_secret_store")


def resolve_secrets_path(config_file: str = "configs/cameras.json", secrets_path: str | None = None) -> Path:
    """Derive ``.camera_secrets.json`` beside ``config_file`` unless explicitly overridden."""
    if secrets_path:
        return Path(secrets_path)
    return Path(config_file).with_name(".camera_secrets.json")


def _chmod_owner_only(path: Path) -> None:
    """Apply restrictive ``0600`` permissions on POSIX hosts (no-op best-effort elsewhere)."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


_DEFAULT_PORTS = {
    "rtsp": 554, "rtsps": 322, "http": 80, "https": 443,
    "rtmp": 1935, "rtmps": 443, "ws": 80, "wss": 443,
}


def _is_usable_password(password: str | None) -> bool:
    return bool(password and not is_masked_password(password))


def _extract_hostport(source: Any) -> str | None:
    """Return normalized ``host:port`` for host-change checks, or ``None`` if unavailable."""
    if not is_network_uri(source):
        return None
    try:
        parts = urlsplit(str(source).strip())
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if not host:
        return None
    host_fmt = f"[{host}]" if ":" in host else host
    eff_port = port if port is not None else _DEFAULT_PORTS.get(parts.scheme.lower())
    return f"{host_fmt}:{eff_port}" if eff_port is not None else host_fmt


def _has_userinfo_at(source: Any) -> bool:
    """Return True when a network URI netloc explicitly includes an ``@`` userinfo separator."""
    if not is_network_uri(source):
        return False
    try:
        return "@" in urlsplit(str(source).strip()).netloc
    except ValueError:
        return False


class CameraSecretStore:
    """Thread-safe local JSON store for per-camera stream credentials."""

    def __init__(self, config_file: str = "configs/cameras.json", secrets_path: str | None = None) -> None:
        self.secrets_path = resolve_secrets_path(config_file, secrets_path)
        self._lock = threading.RLock()

    def _load_all(self) -> dict[str, dict[str, str]]:
        if not self.secrets_path.exists():
            return {}
        try:
            raw = json.loads(self.secrets_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read camera secret store %s: %s", self.secrets_path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}

    def _save_all(self, data: dict[str, dict[str, str]]) -> None:
        parent = self.secrets_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=parent, prefix=".camera_secrets_", suffix=".tmp", delete=False
            ) as tmp:
                json.dump(data, tmp, indent=2)
                tmp.flush()
                tmp_path = Path(tmp.name)
            _chmod_owner_only(tmp_path)
            os.replace(tmp_path, self.secrets_path)
            _chmod_owner_only(self.secrets_path)
        except OSError as exc:
            logger.error("Failed to persist camera secret store %s: %s", self.secrets_path, exc)
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def store_camera_secret(
        self, camera_id: str, *, username: str | None = None, password: str | None = None, source: str | None = None
    ) -> None:
        """Persist credentials for ``camera_id`` without storing masked sentinels."""
        src_user, src_pass = extract_uri_credentials(source) if source else (None, None)
        eff_user = username if username is not None else src_user
        eff_pass = password if _is_usable_password(password) else (src_pass if _is_usable_password(src_pass) else None)
        if not eff_pass:
            return
        host = _extract_hostport(source) if source else None
        with self._lock:
            data = self._load_all()
            entry: dict[str, str] = {"password": eff_pass}
            if eff_user:
                entry["username"] = eff_user
            if host:
                entry["host"] = host
            data[camera_id] = entry
            self._save_all(data)

    def get_camera_secret(self, camera_id: str) -> dict[str, str] | None:
        """Return stored ``{"username", "password"}`` dict for ``camera_id``, or ``None``."""
        with self._lock:
            entry = self._load_all().get(camera_id)
            return dict(entry) if entry else None

    def delete_camera_secret(self, camera_id: str) -> bool:
        """Delete stored credentials for ``camera_id``; return True if an entry was removed."""
        with self._lock:
            data = self._load_all()
            if camera_id not in data:
                return False
            data.pop(camera_id, None)
            self._save_all(data)
            return True

    def resolve_camera_source(self, camera_id: str, source: Any) -> Any:
        """Resolve masked URIs via stored secrets and expand ``${ENV_VAR}`` tokens for runtime use."""
        if not isinstance(source, str) or not is_network_uri(source):
            return source
        if has_plaintext_password(source):
            return expand_env_tokens(source)
        uri_user, uri_pass = extract_uri_credentials(source)
        if is_env_token(uri_pass):
            return expand_env_tokens(source)
        secret = self.get_camera_secret(camera_id)
        if secret and secret.get("password"):
            eff_user = uri_user or secret.get("username")
            injected = inject_uri_credentials(source, username=eff_user, password=secret["password"])
            return expand_env_tokens(injected)
        return expand_env_tokens(source)

    def get_secret_metadata(self, camera_id: str, source: Any = "") -> dict[str, Any]:
        """Return non-secret ``has_password`` and ``source_username`` metadata for API views."""
        uri_user, _ = extract_uri_credentials(source)
        secret = self.get_camera_secret(camera_id) if camera_id else None
        has_pw = bool(has_embedded_password(source) or (secret and secret.get("password")))
        username = uri_user or (secret.get("username") if secret else None)
        return {"has_password": has_pw, "source_username": username}

    def prepare_entry_source(
        self,
        camera_id: str,
        source: Any,
        *,
        password: str | None = None,
        is_update: bool = False,
        previous_source: Any = None,
    ) -> tuple[Any, dict[str, Any]]:
        """Extract/persist secrets outside pool locks and return ``(redacted_source, metadata)``."""
        if not is_network_uri(source):
            self.delete_camera_secret(camera_id)
            return source, {"has_password": False, "source_username": None}
        uri_user, uri_pass = extract_uri_credentials(source)
        if _is_usable_password(password):
            self.store_camera_secret(camera_id, username=uri_user, password=password, source=source)
            redacted = inject_uri_credentials(source, username=uri_user, password=MASKED_PASSWORD)
            return redacted, {"has_password": True, "source_username": uri_user}
        if has_plaintext_password(source):
            self.store_camera_secret(camera_id, username=uri_user, password=uri_pass, source=source)
            return redact_source_uri(source), {"has_password": True, "source_username": uri_user}
        if is_env_token(uri_pass):
            self.delete_camera_secret(camera_id)
            return source, {"has_password": True, "source_username": uri_user}
        return self._prepare_existing_or_masked(camera_id, source, uri_user, uri_pass, password=password, is_update=is_update, previous_source=previous_source)

    def _prepare_existing_or_masked(
        self,
        camera_id: str,
        source: Any,
        uri_user: str | None,
        uri_pass: str | None,
        *,
        password: str | None = None,
        is_update: bool = False,
        previous_source: Any = None,
    ) -> tuple[Any, dict[str, Any]]:
        """Preserve, clear username, drop on host change, or strip orphan ``****`` when no new secret is supplied."""
        existing = self.get_camera_secret(camera_id)
        if existing and existing.get("password"):
            new_host = _extract_hostport(source)
            prev_host = _extract_hostport(previous_source) or existing.get("host")
            has_masked = is_masked_password(uri_pass) or is_masked_password(password)
            if prev_host and new_host and prev_host != new_host and not has_masked:
                self.delete_camera_secret(camera_id)
                return redact_source_uri(source), {"has_password": False, "source_username": uri_user}
            eff_user = None if (_has_userinfo_at(source) and not uri_user) else (uri_user or existing.get("username"))
            if eff_user != existing.get("username") or (new_host and new_host != existing.get("host")):
                self.store_camera_secret(camera_id, username=eff_user, password=existing["password"], source=source)
            masked = inject_uri_credentials(source, username=eff_user, password=MASKED_PASSWORD)
            return masked, {"has_password": True, "source_username": eff_user}
        if is_masked_password(uri_pass):
            stripped = inject_uri_credentials(source, username=uri_user, password="")
            return stripped, {"has_password": False, "source_username": uri_user}
        return redact_source_uri(source), {"has_password": has_embedded_password(source), "source_username": uri_user}

    def migrate_inline_secrets(self, configs: dict[str, dict[str, Any]] | list[dict[str, Any]]) -> bool:
        """One-way idempotent migration moving inline ``cameras.json`` passwords into the secret store."""
        entries = list(configs.values()) if isinstance(configs, dict) else list(configs)
        changed = False
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            cam_id = str(entry.get("id") or "").strip()
            src = entry.get("source")
            if not cam_id or not is_network_uri(src):
                continue
            if has_plaintext_password(src):
                uri_user, uri_pass = extract_uri_credentials(src)
                self.store_camera_secret(cam_id, username=uri_user, password=uri_pass, source=src)
                entry["source"] = redact_source_uri(src)
                entry["has_password"] = True
                entry["source_username"] = uri_user
                changed = True
            elif "password" in entry:
                raw_pw = entry.pop("password", None)
                if _is_usable_password(raw_pw):
                    uri_user, _ = extract_uri_credentials(src)
                    self.store_camera_secret(cam_id, username=uri_user, password=str(raw_pw), source=src)
                    entry["source"] = inject_uri_credentials(str(src), username=uri_user, password=MASKED_PASSWORD)
                    entry["has_password"] = True
                    entry["source_username"] = uri_user
                changed = True
        return changed


def resolve_preset_or_source(req: Any, build_url: Any) -> Any:
    """Build preset URL only when source is empty or matches preset (keep manual edits)."""
    src, raw_pw = req.source, getattr(req, "password", "") or ""
    if req.preset and req.ip and not is_masked_password(raw_pw):
        built = build_url(
            preset=req.preset, ip=req.ip, port=getattr(req, "port", 554) or 554,
            username=getattr(req, "username", "") or "", password=raw_pw,
            channel=getattr(req, "channel", 1) or 1, stream=getattr(req, "stream", "main") or "main",
        )
        if not src or redact_source_uri(src) == redact_source_uri(built):
            src = built
    return "synthetic" if src in (None, "") else src


def resolve_test_source(
    secret_store: CameraSecretStore | None,
    camera_id: str | None,
    source: Any,
    camera_configs: dict[str, dict[str, Any]] | None = None,
) -> Any:
    """Resolve stored credentials for test probes only when the target host matches."""
    cid = str(camera_id or "").strip()
    if not cid or secret_store is None or not is_network_uri(source) or has_plaintext_password(source):
        return source
    _, uri_pass = extract_uri_credentials(source)
    if is_env_token(uri_pass):
        return source
    secret = secret_store.get_camera_secret(cid)
    if not secret or not secret.get("password"):
        return source
    new_host = _extract_hostport(source)
    cfg_src = (camera_configs or {}).get(cid, {}).get("source")
    allowed_host = secret.get("host") or _extract_hostport(cfg_src)
    if allowed_host and new_host and allowed_host != new_host:
        return source
    return secret_store.resolve_camera_source(cid, source)


def sanitize_camera_payload(
    cfg: dict[str, Any] | None, secret_store: CameraSecretStore | None = None
) -> dict[str, Any] | None:
    """Return a copy of a camera config dict guaranteed free of plaintext passwords."""
    if cfg is None:
        return None
    out = dict(cfg)
    out.pop("password", None)
    raw_source = out.get("source")
    cam_id = str(out.get("id") or "")
    out["source"] = redact_source_uri(raw_source) if is_network_uri(raw_source) else raw_source
    if secret_store is not None and cam_id:
        meta = secret_store.get_secret_metadata(cam_id, raw_source)
    else:
        uri_user, _ = extract_uri_credentials(raw_source)
        meta = {
            "has_password": bool(out.get("has_password") or has_embedded_password(raw_source)),
            "source_username": out.get("source_username") if out.get("source_username") is not None else uri_user,
        }
    out["has_password"] = meta["has_password"]
    out["source_username"] = meta["source_username"]
    return out
