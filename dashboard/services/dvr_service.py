"""Thread-safe Rolling CMAF/fMP4 DVR session registry and asset resolver (ADR-24)."""

from pathlib import Path
import re
import threading
from typing import Any

from intelligent_tracker.video.dvr_ring import RollingDvrWriter

_SAFE_ASSET_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SEGMENT_RE = re.compile(r"^seg_\d{6}\.m4s$")

_MIME_TYPES = {
    "index.m3u8": "application/vnd.apple.mpegurl",
    "init.mp4": "video/mp4",
}


def validate_dvr_asset_name(asset_name: str) -> str:
    """Validate and classify a DVR HLS asset filename, rejecting any path traversal."""
    if not asset_name or "/" in asset_name or "\\" in asset_name or ".." in asset_name or "\x00" in asset_name:
        raise ValueError("Invalid DVR asset name")
    if not _SAFE_ASSET_RE.match(asset_name):
        raise ValueError("Invalid DVR asset name")
    if asset_name in _MIME_TYPES:
        return _MIME_TYPES[asset_name]
    if _SEGMENT_RE.match(asset_name):
        return "video/iso.segment"
    raise ValueError("Unsupported DVR asset type")


class DvrService:
    """App-scoped registry of active and recently finalized RollingDvrWriter sessions."""

    def __init__(self, max_recent: int = 32) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._max_recent = max(4, int(max_recent))

    def register_session(
        self,
        dvr_id: str,
        camera_id: str,
        filename: str,
        writer: RollingDvrWriter,
    ) -> dict[str, Any]:
        """Register an active RollingDvrWriter session."""
        entry = {
            "dvr_id": dvr_id,
            "camera_id": camera_id,
            "filename": filename,
            "dvr_dir": Path(writer.dvr_dir),
            "writer": writer,
            "active": True,
            "started_at": writer.started_at,
        }
        with self._lock:
            self._sessions[dvr_id] = entry
            self._prune_finalized_locked()
        return self.get_manifest(dvr_id) or {"dvr_id": dvr_id, "camera_id": camera_id, "filename": filename}

    def _prune_finalized_locked(self) -> None:
        finalized = [k for k, v in self._sessions.items() if not v.get("active")]
        while len(finalized) > self._max_recent:
            oldest_key = finalized.pop(0)
            self._sessions.pop(oldest_key, None)

    def mark_finalized(self, dvr_id: str) -> None:
        """Mark a DVR session as finalized (still queryable for recent manifest/remux checks)."""
        with self._lock:
            entry = self._sessions.get(dvr_id)
            if entry is not None:
                entry["active"] = False
                self._prune_finalized_locked()

    def get_active_for_camera(self, camera_id: str) -> dict[str, Any] | None:
        """Return manifest dict for the currently active DVR session on camera_id, if any."""
        with self._lock:
            candidates = [
                v for v in self._sessions.values()
                if v.get("camera_id") == camera_id and v.get("active")
            ]
        if not candidates:
            return None
        entry = candidates[-1]
        return self._build_entry_manifest(entry)

    def _build_entry_manifest(self, entry: dict[str, Any]) -> dict[str, Any]:
        writer = entry.get("writer")
        manifest = writer.dvr_manifest() if writer is not None else {"dvr_id": entry["dvr_id"], "active": False}
        manifest["camera_id"] = entry["camera_id"]
        manifest["filename"] = entry["filename"]
        manifest["started_at"] = entry.get("started_at")
        manifest["active"] = bool(entry.get("active") and manifest.get("active", False))
        return manifest

    def list_sessions(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        """List registered DVR sessions with live window metadata."""
        with self._lock:
            entries = list(self._sessions.values())
        result: list[dict[str, Any]] = []
        for entry in entries:
            if active_only and not entry.get("active"):
                continue
            manifest = self._build_entry_manifest(entry)
            if active_only and not manifest.get("active"):
                continue
            result.append(manifest)
        return result

    def get_manifest(self, dvr_id: str) -> dict[str, Any] | None:
        """Return live manifest for a specific dvr_id or None if unknown."""
        with self._lock:
            entry = self._sessions.get(dvr_id)
        if entry is None:
            return None
        return self._build_entry_manifest(entry)

    def resolve_asset(self, dvr_id: str, asset_name: str) -> tuple[str, bytes | Path, str] | None:
        """Resolve a validated HLS asset ('bytes' or 'file', payload, media_type) or None."""
        mime_type = validate_dvr_asset_name(asset_name)
        with self._lock:
            entry = self._sessions.get(dvr_id)
        if entry is None:
            return None
        dvr_dir = Path(entry["dvr_dir"]).resolve()
        if asset_name == "index.m3u8":
            writer = entry.get("writer")
            text = writer.get_playlist_text() if writer is not None else ""
            if text:
                return "bytes", text.encode("utf-8"), mime_type
            disk_m3u8 = (dvr_dir / "index.m3u8").resolve()
            if disk_m3u8.parent == dvr_dir and disk_m3u8.is_file():
                return "bytes", disk_m3u8.read_bytes(), mime_type
            return None
        target = (dvr_dir / asset_name).resolve()
        if target.parent != dvr_dir or not target.is_file():
            return None
        return "file", target, mime_type

    def update_active_max_storage_mb(
        self, max_storage_mb: float, segment_seconds: int | None = None,
    ) -> int:
        """Propagate an updated max_storage_mb cap to all active DVR writers."""
        with self._lock:
            writers = [
                entry.get("writer")
                for entry in self._sessions.values()
                if entry.get("active") and entry.get("writer") is not None
            ]
        updated = 0
        for writer in writers:
            if writer is None:
                continue
            if hasattr(writer, "update_max_storage_mb"):
                writer.update_max_storage_mb(float(max_storage_mb))
                updated += 1
            else:
                cfg = getattr(writer, "config", None)
                if cfg is not None:
                    try:
                        cfg.max_storage_mb = float(max_storage_mb)
                        if segment_seconds is not None and hasattr(cfg, "segment_seconds"):
                            cfg.segment_seconds = int(segment_seconds)
                        updated += 1
                    except Exception:
                        pass
        return updated

    def get_session_for_finalize(self, dvr_id: str) -> dict[str, Any] | None:
        """Return session metadata and writer reference for lock-free finalization, or None."""
        with self._lock:
            entry = self._sessions.get(dvr_id)
            if entry is None:
                return None
            return {
                "dvr_id": entry["dvr_id"],
                "camera_id": entry.get("camera_id", ""),
                "filename": entry.get("filename", ""),
                "active": bool(entry.get("active", False)),
                "writer": entry.get("writer"),
            }

    def clear(self) -> None:
        """Clear all registered sessions (for isolated test cleanup)."""
        with self._lock:
            self._sessions.clear()


_default_dvr_service = DvrService()


def get_dvr_service() -> DvrService:
    """Return the process-wide DvrService singleton."""
    return _default_dvr_service


def set_dvr_service(service: DvrService) -> None:
    """Replace the process-wide DvrService singleton (used in tests/app init)."""
    global _default_dvr_service
    _default_dvr_service = service
