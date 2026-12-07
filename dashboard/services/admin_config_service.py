"""Centralized YAML Admin Configuration, Profile Switching & Guarded Wipe (ADR-24)."""

from copy import deepcopy
import os
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any
import yaml

from dashboard.services.data_reset_service import build_reset_plan, execute_reset_items, resolve_reset_paths
from dashboard.services.dvr_service import get_dvr_service

DEFAULT_SETTINGS_PATH = Path("configs/app_settings.yaml")

AVAILABLE_PROFILES: dict[str, str] = {
    "default": "configs/default.yaml",
    "demo": "configs/demo.yaml",
    "retail": "configs/retail.yaml",
    "alert_demo": "configs/alert_demo.yaml",
}

WIPE_SCOPES = frozenset({"db", "crops", "reports", "videos", "dvr", "debug_session"})
_FORBIDDEN_SECRET_KEYS = frozenset({
    "password", "admin_password", "password_hash", "secret",
    "shared_secret", "session_secret", "api_key", "token",
})

DEFAULT_SETTINGS: dict[str, Any] = {
    "schema_version": 1,
    "active_profile": "default",
    "dvr": {
        "enabled": True,
        "max_storage_mb": 512.0,
        "segment_seconds": 2,
        "auto_cleanup_days": 7,
    },
    "auth": {
        "require_login_for_view": False,
        "session_ttl_hours": 12,
        "hub_delegation_enabled": True,
    },
    "enterprise_hub": {
        "enabled": False,
        "base_url": "",
        "device_id": "",
        "sync_interval_s": 30,
    },
}


def _reject_secret_keys(data: Any, prefix: str = "") -> None:
    """Reject any attempt to persist secret-bearing keys inside app_settings.yaml."""
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        lowered = str(key).strip().lower()
        if lowered in _FORBIDDEN_SECRET_KEYS:
            raise ValueError(f"Secret key '{prefix}{key}' must be configured via environment variables, not YAML.")
        if isinstance(value, dict):
            _reject_secret_keys(value, prefix=f"{prefix}{key}.")


def _normalize_dvr_section(dvr: dict[str, Any], base_dvr: dict[str, Any]) -> None:
    base_dvr["enabled"] = bool(dvr.get("enabled", base_dvr["enabled"]))
    max_mb = float(dvr.get("max_storage_mb", base_dvr["max_storage_mb"]))
    if max_mb < 16.0 or max_mb > 1048576.0:
        raise ValueError("dvr.max_storage_mb must be between 16 and 1048576 MB")
    seg_s = int(dvr.get("segment_seconds", base_dvr["segment_seconds"]))
    if seg_s < 1 or seg_s > 10:
        raise ValueError("dvr.segment_seconds must be between 1 and 10 seconds")
    cleanup = int(dvr.get("auto_cleanup_days", base_dvr["auto_cleanup_days"]))
    if cleanup < 0 or cleanup > 3650:
        raise ValueError("dvr.auto_cleanup_days must be between 0 and 3650")
    base_dvr.update({"max_storage_mb": max_mb, "segment_seconds": seg_s, "auto_cleanup_days": cleanup})


def _normalize_auth_and_hub(raw: dict[str, Any], base: dict[str, Any]) -> None:
    if isinstance(raw.get("auth"), dict):
        auth = raw["auth"]
        base["auth"]["require_login_for_view"] = bool(
            auth.get("require_login_for_view", base["auth"]["require_login_for_view"])
        )
        ttl_h = int(auth.get("session_ttl_hours", base["auth"]["session_ttl_hours"]))
        if ttl_h < 1 or ttl_h > 168:
            raise ValueError("auth.session_ttl_hours must be between 1 and 168")
        base["auth"]["session_ttl_hours"] = ttl_h
        base["auth"]["hub_delegation_enabled"] = bool(
            auth.get("hub_delegation_enabled", base["auth"]["hub_delegation_enabled"])
        )
    if isinstance(raw.get("enterprise_hub"), dict):
        hub = raw["enterprise_hub"]
        base["enterprise_hub"]["enabled"] = bool(hub.get("enabled", base["enterprise_hub"]["enabled"]))
        base["enterprise_hub"]["base_url"] = str(hub.get("base_url", base["enterprise_hub"]["base_url"])).strip()
        base["enterprise_hub"]["device_id"] = str(hub.get("device_id", base["enterprise_hub"]["device_id"])).strip()
        interval = int(hub.get("sync_interval_s", base["enterprise_hub"]["sync_interval_s"]))
        if interval < 5 or interval > 3600:
            raise ValueError("enterprise_hub.sync_interval_s must be between 5 and 3600")
        base["enterprise_hub"]["sync_interval_s"] = interval


def _normalize_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and merge raw YAML dict onto DEFAULT_SETTINGS."""
    base = deepcopy(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return base
    _reject_secret_keys(raw)
    profile = str(raw.get("active_profile", base["active_profile"])).strip()
    if profile not in AVAILABLE_PROFILES:
        raise ValueError(f"Unknown profile '{profile}'. Valid: {sorted(AVAILABLE_PROFILES)}")
    base["active_profile"] = profile
    if isinstance(raw.get("dvr"), dict):
        _normalize_dvr_section(raw["dvr"], base["dvr"])
    _normalize_auth_and_hub(raw, base)
    return base


def _deep_merge_dict(target: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(target)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dict(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _build_secret_status() -> dict[str, Any]:
    """Return masked boolean configuration status for env-only secrets (never raw values)."""
    return {
        "admin_password_configured": bool(
            os.getenv("TRACKER_ADMIN_PASSWORD_HASH", "").strip()
            or os.getenv("TRACKER_ADMIN_PASSWORD", "").strip()
        ),
        "session_secret_configured": bool(os.getenv("TRACKER_SESSION_SECRET", "").strip()),
        "shared_secret_configured": bool(os.getenv("TRACKER_SHARED_SECRET", "").strip()),
        "auth_mode": (os.getenv("IT_AUTH_MODE", "enforce").strip().lower() or "enforce"),
    }


def _atomic_write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".app_settings_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(rendered)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _path_stat_sig(path: Path) -> tuple[int, int] | None:
    """Return (mtime_ns, size) for cache invalidation, or None when missing."""
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


class AdminConfigService:
    """Thread-safe YAML admin settings store with live DVR/profile propagation and guarded wipe."""

    def __init__(
        self, settings_path: str | Path | None = None, *, dvr_service: Any = None,
        camera_pool: Any = None, video_job_manager: Any = None,
    ) -> None:
        env_path = os.getenv("TRACKER_APP_SETTINGS_PATH", "").strip()
        resolved = Path(settings_path) if settings_path is not None else Path(env_path or DEFAULT_SETTINGS_PATH)
        self._path = resolved
        self._dvr_service, self._camera_pool, self._video_job_manager = dvr_service, camera_pool, video_job_manager
        self._lock = threading.RLock()
        self._cached_stat_sig: tuple[int, int] | None = None
        self._settings = self._load_from_disk()
        self._cached_stat_sig = _path_stat_sig(self._path)

    @property
    def settings_path(self) -> Path:
        return self._path

    def _load_from_disk(self) -> dict[str, Any]:
        if not self._path.is_file():
            return deepcopy(DEFAULT_SETTINGS)
        try:
            raw = yaml.safe_load(self._path.read_text(encoding="utf-8"))
            return _normalize_settings(raw)
        except Exception:
            return deepcopy(DEFAULT_SETTINGS)

    def get_settings(self) -> dict[str, Any]:
        """Return validated settings alongside masked secret status and profile catalog."""
        with self._lock:
            sig = _path_stat_sig(self._path)
            if sig != self._cached_stat_sig:
                self._settings = self._load_from_disk()
                self._cached_stat_sig = sig
            snapshot = deepcopy(self._settings)
        snapshot["secret_status"] = _build_secret_status()
        snapshot["available_profiles"] = dict(AVAILABLE_PROFILES)
        snapshot["settings_path"] = str(self._path)
        return snapshot

    def get_dvr_defaults(self) -> dict[str, Any]:
        """Return active DVR ring settings for new RollingDvrWriter sessions."""
        with self._lock:
            sig = _path_stat_sig(self._path)
            if sig != self._cached_stat_sig:
                self._settings = self._load_from_disk()
                self._cached_stat_sig = sig
            return deepcopy(self._settings["dvr"])

    def _propagate_live_dvr(self, dvr_cfg: dict[str, Any]) -> int:
        svc = self._dvr_service if self._dvr_service is not None else get_dvr_service()
        if hasattr(svc, "update_active_max_storage_mb"):
            return int(
                svc.update_active_max_storage_mb(
                    float(dvr_cfg["max_storage_mb"]),
                    segment_seconds=int(dvr_cfg["segment_seconds"]),
                )
            )
        return 0

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate, atomically persist, and live-propagate operational settings."""
        if not isinstance(patch, dict):
            raise ValueError("Settings payload must be a JSON object")
        _reject_secret_keys(patch)
        clean_patch = {
            k: v for k, v in patch.items()
            if k in ("active_profile", "dvr", "auth", "enterprise_hub")
        }
        with self._lock:
            sig = _path_stat_sig(self._path)
            if sig != self._cached_stat_sig:
                self._settings = self._load_from_disk()
            merged = _deep_merge_dict(self._settings, clean_patch)
            validated = _normalize_settings(merged)
            _atomic_write_yaml(self._path, validated)
            self._settings = validated
            self._cached_stat_sig = _path_stat_sig(self._path)
        self._apply_profile_env(validated["active_profile"])
        propagated = self._propagate_live_dvr(validated["dvr"])
        result = self.get_settings()
        result["propagated_dvr_sessions"] = propagated
        return result

    def _apply_profile_env(self, profile_name: str) -> str:
        profile_path = AVAILABLE_PROFILES[profile_name]
        os.environ["TRACKER_CONFIG"] = profile_path
        if profile_name == "alert_demo":
            os.environ["IT_LOAD_DEMO_SCENARIOS"] = "1"
        elif os.environ.get("IT_LOAD_DEMO_SCENARIOS") == "1" and profile_name != "alert_demo":
            os.environ.pop("IT_LOAD_DEMO_SCENARIOS", None)
        return profile_path

    def switch_profile(self, profile_name: str) -> dict[str, Any]:
        """Switch active configuration profile and persist to app_settings.yaml."""
        name = str(profile_name or "").strip()
        if name not in AVAILABLE_PROFILES:
            raise ValueError(f"Unknown profile '{name}'. Valid: {sorted(AVAILABLE_PROFILES)}")
        result = self.update_settings({"active_profile": name})
        result["active_profile_path"] = AVAILABLE_PROFILES[name]
        return result

    def wipe_custom_data(self, scopes: list[str], confirm_token: str, *, base_dir: Path | None = None) -> dict[str, Any]:
        """Selectively wipe requested data scopes when guarded by confirm_token == 'WIPE'."""
        if confirm_token != "WIPE":
            raise ValueError("Confirmation token must be exact string 'WIPE'")
        requested = [str(s).strip().lower() for s in (scopes or []) if str(s).strip()]
        if not requested:
            raise ValueError("At least one wipe scope must be specified")
        invalid = [s for s in requested if s not in WIPE_SCOPES]
        if invalid:
            raise ValueError(f"Invalid wipe scopes: {invalid}. Allowed: {sorted(WIPE_SCOPES)}")
        if "dvr" in requested or "videos" in requested:
            _assert_wipe_scopes_idle(requested, self._dvr_service, self._camera_pool, self._video_job_manager)
        paths = resolve_reset_paths(base_dir)
        plan = {item.key: item for item in build_reset_plan(paths)}
        selected_items = [plan[s] for s in requested if s != "dvr" and s in plan]
        removed, errors = self._wipe_dvr_cache(paths) if "dvr" in requested else ([], [])
        if selected_items:
            summary = execute_reset_items(selected_items, repo_root=paths.repo_root)
            removed.extend(str(i.get("key")) for i in summary.get("items", []) if i.get("files_removed", 0) > 0)
            errors.extend(summary.get("errors", []))
        return {"status": "ok" if not errors else "partial", "scopes": requested, "removed": removed, "errors": errors}

    @staticmethod
    def _wipe_dvr_cache(paths: Any) -> tuple[list[str], list[str]]:
        dvr_dir = paths.videos_dir / ".dvr"
        if not dvr_dir.exists():
            return [], []
        try:
            shutil.rmtree(dvr_dir, ignore_errors=False)
            return [str(dvr_dir)], []
        except OSError as exc:
            return [], [f"{dvr_dir}: {exc}"]


def _assert_wipe_scopes_idle(requested: list[str], dvr_service: Any, pool: Any, job_mgr: Any) -> None:
    """Reject wiping DVR/videos while active recordings or transcode jobs are running."""
    svc = dvr_service if dvr_service is not None else get_dvr_service()
    active_dvr = svc.list_sessions(active_only=True) if hasattr(svc, "list_sessions") else []
    if active_dvr:
        raise ValueError(f"Cannot wipe DVR/videos while {len(active_dvr)} active DVR session(s) are running")
    if "videos" not in requested:
        return
    if pool is None:
        import dashboard.dependencies as _deps
        pool = getattr(_deps, "_camera_pool", None)
    if pool is not None and any(getattr(m, "is_recording", False) for m in list(getattr(pool, "streams", {}).values())):
        raise ValueError("Cannot wipe videos while active camera recording(s) are running")
    if job_mgr is None:
        from dashboard.services.video_jobs_service import get_video_job_manager
        job_mgr = get_video_job_manager()
    if job_mgr is not None and hasattr(job_mgr, "list_jobs") and any(getattr(j, "job_type", "") == "transcode" for j in job_mgr.list_jobs(active_only=True)):
        raise ValueError("Cannot wipe videos while active transcode job(s) are running")


_service_lock = threading.Lock()
_default_admin_config_service: AdminConfigService | None = None


def get_admin_config_service() -> AdminConfigService:
    """Return the process-wide AdminConfigService singleton."""
    global _default_admin_config_service
    with _service_lock:
        if _default_admin_config_service is None:
            _default_admin_config_service = AdminConfigService()
        return _default_admin_config_service


def set_admin_config_service(service: AdminConfigService | None) -> None:
    """Override or reset the process-wide AdminConfigService singleton."""
    global _default_admin_config_service
    with _service_lock:
        _default_admin_config_service = service
