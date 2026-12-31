#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Environment-Agnostic Camera & Path Resolver.

Provides:
- Bidirectional normalization of video file paths between Docker (/app/data/...) and host (data/...).
- Dynamic hardware device re-mapping using persistent device friendly names (e.g. 'GoPro Webcam').
- Safe resolution of 'real' / 'auto' physical sources that strictly rejects virtual loopback devices (OBS).
"""

import logging
from collections.abc import Collection
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union, Any
from urllib.parse import quote

from intelligent_tracker.camera_device import CameraDeviceHandler
from intelligent_tracker.video.uri_redaction import (
    MASKED_PASSWORD,
    extract_uri_credentials,
    is_env_token,
    is_network_uri,
    redact_source_uri,
    redact_text_credentials,
)

logger = logging.getLogger("intelligent_tracker.camera_resolver")

# Project root directory (intelligent_tracker repository root)
WORKSPACE_ROOT = Path(__file__).resolve().parents[1]


def _match_device_by_name(
    infos: List[Dict[str, Any]],
    target_idx: int,
    device_name: Optional[str],
) -> Optional[Tuple[int, Dict[str, Any]]]:
    """Match a registered hardware camera by friendly name and log index drift."""
    if not device_name:
        return None
    clean_target = device_name.strip().lower()
    for info in infos:
        name = str(info.get("name", ""))
        if clean_target in name.lower():
            cur_idx = int(info["index"])
            if cur_idx != target_idx:
                logger.info("Hardware device '%s' shifted from index #%d to index #%d", device_name, target_idx, cur_idx)
            return cur_idx, {
                "resolved_by": "device_name_match",
                "device_index": cur_idx,
                "device_name": name,
                "device_path": info.get("device_path", ""),
                "is_virtual": bool(info.get("is_virtual", False)),
                "original_index": target_idx,
                "status": "ok",
            }
    return None


def _redact_attempted_paths(raw: str, attempted: List[str]) -> List[str]:
    """Redact credentials (raw, percent-encoded, or URI-embedded) from candidate file paths."""
    _, raw_pw = extract_uri_credentials(raw)
    needles = (
        tuple(dict.fromkeys((raw_pw, quote(raw_pw, safe=""))))
        if (raw_pw and not is_env_token(raw_pw))
        else ()
    )
    sanitized: List[str] = []
    for path_str in attempted:
        cleaned = path_str
        for needle in needles:
            cleaned = cleaned.replace(needle, MASKED_PASSWORD)
        sanitized.append(redact_text_credentials(cleaned))
    return sanitized


class CameraPathResolver:
    """
    Environment-agnostic camera source and storage path resolver.
    Guarantees container-host parity and resilient device indexing across reboots.
    """

    @staticmethod
    def get_workspace_root() -> Path:
        """Return the absolute Path to the workspace root directory."""
        return WORKSPACE_ROOT

    @classmethod
    def normalize_source_path(cls, path_str: str) -> str:
        """
        Normalize video file paths to cross-platform POSIX relative standards where possible.
        Strips redundant '/app/' container prefixes and host-absolute workspace prefixes.
        """
        if not path_str or not isinstance(path_str, str):
            return ""

        cleaned = path_str.strip().replace("\\", "/")
        if cleaned.startswith("./"):
            cleaned = cleaned[2:]

        ws_prefix = cls.get_workspace_root().as_posix().rstrip("/") + "/"
        if cleaned.lower().startswith(ws_prefix.lower()):
            cleaned = cleaned[len(ws_prefix):]
        elif not CameraDeviceHandler.is_container_environment() or cleaned.startswith(("/app/data/", "app/data/")):
            if cleaned.startswith("/app/"):
                cleaned = cleaned[5:]
            elif cleaned.startswith("app/"):
                cleaned = cleaned[4:]

        return cleaned

    @classmethod
    def _build_file_candidates(cls, raw: str, normalized: str, filename: str) -> List[Path]:
        """Construct ordered candidate file paths across host and container environments."""
        ws_root = cls.get_workspace_root()
        candidates = [
            Path(raw),
            Path(normalized),
            ws_root / raw.lstrip("/\\"),
            ws_root / normalized.lstrip("/\\"),
            ws_root / "data" / "videos" / filename,
            Path("data/videos") / filename,
        ]
        if CameraDeviceHandler.is_container_environment():
            candidates.append(Path("/app") / normalized.lstrip("/\\"))
            candidates.append(Path("/app/data/videos") / filename)
        return candidates

    @classmethod
    def resolve_file_source(cls, source_path: str) -> Tuple[Optional[str], Optional[str], List[str]]:
        """
        Search for a video file source across host and container paths.

        Returns:
            Tuple of (resolved_path_or_None, error_code_or_None, attempted_paths_list)
        """
        attempted: List[str] = []
        raw = str(source_path).strip()
        if not raw:
            return None, "EMPTY_SOURCE", attempted

        normalized = cls.normalize_source_path(raw)
        filename = Path(normalized).name
        for candidate in cls._build_file_candidates(raw, normalized, filename):
            cand_str = str(candidate)
            if cand_str not in attempted:
                attempted.append(cand_str)
            try:
                if candidate.is_file():
                    logger.debug("Resolved video file '%s' to '%s'", raw, candidate)
                    return str(candidate.resolve()), None, attempted
            except (OSError, ValueError):
                continue

        safe_attempted = _redact_attempted_paths(raw, attempted)
        logger.warning("Video file not found for source '%s'. Attempted: %s", redact_source_uri(raw), safe_attempted)
        return None, "FILE_NOT_FOUND", safe_attempted

    @staticmethod
    def _find_active_physical_camera(
        infos_by_idx: Dict[int, Dict[str, Any]], active_indices: Optional[Collection[int]]
    ) -> Optional[Tuple[int, Dict[str, Any]]]:
        if not active_indices:
            return None
        for active_idx in sorted(set(active_indices)):
            info = infos_by_idx.get(active_idx)
            if info is not None and not info.get("is_virtual", False):
                return active_idx, {
                    "resolved_by": "active_physical_camera", "device_index": active_idx,
                    "device_name": info["name"], "device_path": info.get("device_path", ""),
                    "is_virtual": False, "status": "ok",
                }
        return None

    @staticmethod
    def _no_physical_camera_result() -> Tuple[str, Dict[str, Any]]:
        logger.warning("No physical camera found; refusing virtual camera fallback for 'real'")
        return "", {
            "resolved_by": "no_physical_camera", "status": "error",
            "error": "No physical hardware camera available", "error_code": "NO_PHYSICAL_CAMERA_AVAILABLE",
        }

    @classmethod
    def _resolve_auto_camera(
        cls,
        prefer_physical: bool = True,
        active_indices: Optional[Collection[int]] = None,
    ) -> Tuple[Union[str, int], Dict[str, Any]]:
        """Resolve 'real'/'auto' sources while strictly preferring physical cameras."""
        infos = CameraDeviceHandler.get_device_infos()
        infos_by_idx = {d["index"]: d for d in infos}
        physical = [d for d in infos if not d.get("is_virtual", False)]
        if prefer_physical:
            active_match = cls._find_active_physical_camera(infos_by_idx, active_indices)
            if active_match is not None:
                return active_match
            if infos and not physical:
                return cls._no_physical_camera_result()
        find_kwargs: Dict[str, Any] = {"prefer_physical": prefer_physical}
        if active_indices:
            find_kwargs["active_indices"] = active_indices
        if prefer_physical and physical:
            find_kwargs["candidate_indices"] = [int(d["index"]) for d in physical]
        idx = CameraDeviceHandler.find_first_working_camera(**find_kwargs)
        if idx is not None:
            info = infos_by_idx.get(idx)
            dev_name = info["name"] if info else CameraDeviceHandler.get_friendly_name(idx)
            dev_path = info.get("device_path", "") if info else ""
            is_virt = bool(info.get("is_virtual", False)) if info else CameraDeviceHandler.is_virtual_device(dev_name, dev_path)
            return idx, {
                "resolved_by": "auto_detect", "device_index": idx, "device_name": dev_name,
                "device_path": dev_path, "is_virtual": is_virt, "status": "ok",
            }
        if physical:
            chosen = physical[0]
            logger.warning("Auto-detect had no open stream; falling back to physical device #%d (%s)", chosen["index"], chosen["name"])
            return chosen["index"], {
                "resolved_by": "physical_registry_fallback", "device_index": chosen["index"],
                "device_name": chosen["name"], "device_path": chosen.get("device_path", ""),
                "is_virtual": False, "status": "ok",
            }
        return cls._no_physical_camera_result()

    @classmethod
    def _resolve_numeric_camera(
        cls, target_idx: int, device_name: Optional[str]
    ) -> Tuple[Union[str, int], Dict[str, Any]]:
        """Resolve a numeric camera index with friendly-name drift remapping and registry metadata."""
        infos = CameraDeviceHandler.get_device_infos()
        name_match = _match_device_by_name(infos, target_idx, device_name)
        if name_match is not None:
            return name_match
        by_idx = {int(d["index"]): d for d in infos}
        matched = by_idx.get(target_idx)
        in_registry = (matched is not None) if infos else None
        resolved_name = str(matched["name"]) if matched else f"USB Camera {target_idx}"
        dev_path = str(matched.get("device_path", "")) if matched else ""
        is_virt = bool(matched["is_virtual"]) if matched else CameraDeviceHandler.is_virtual_device(resolved_name, dev_path)
        if is_virt:
            # Numeric indices (e.g. "0") may land on a virtual camera after re-enumeration; warn, never silently reindex.
            logger.warning("Numeric camera index #%d resolves to virtual device '%s'", target_idx, resolved_name)
        return target_idx, {
            "resolved_by": "numeric_index",
            "device_index": target_idx,
            "device_name": resolved_name,
            "device_path": dev_path,
            "is_virtual": is_virt,
            "device_in_registry": in_registry,
            "available_device_count": len(infos),
            "status": "ok",
        }

    @classmethod
    def resolve_camera_source(
        cls,
        source: Union[str, int],
        device_name: Optional[str] = None,
        prefer_physical: bool = True,
        active_indices: Optional[Collection[int]] = None,
    ) -> Tuple[Union[str, int], Dict[str, Any]]:
        """Resolve camera source to a live runtime handle (int device index, file path, or URL)."""
        s_str = str(source).strip()
        lower_s = s_str.lower()
        if lower_s in ("synthetic", "mock", "test", "demo"):
            return "synthetic", {"resolved_by": "synthetic", "status": "ok"}
        if is_network_uri(s_str):
            return s_str, {"resolved_by": "network_stream", "status": "ok"}
        if lower_s in ("libcamera", "rpi", "picamera", "rpicam") or lower_s.startswith("libcamerasrc"):
            return "libcamera", {"resolved_by": "libcamera", "status": "ok"}
        if lower_s in ("real", "auto", "physical", "hardware", "webcam"):
            return cls._resolve_auto_camera(prefer_physical=prefer_physical, active_indices=active_indices)
        if s_str.isdigit() or isinstance(source, int):
            return cls._resolve_numeric_camera(int(source), device_name)

        for info in CameraDeviceHandler.get_device_infos():
            name = str(info.get("name", ""))
            if lower_s in name.lower():
                return int(info["index"]), {
                    "resolved_by": "friendly_name_string",
                    "device_index": int(info["index"]),
                    "device_name": name,
                    "device_path": info.get("device_path", ""),
                    "is_virtual": bool(info.get("is_virtual", False)),
                    "status": "ok",
                }

        resolved_file, err_code, attempted = cls.resolve_file_source(s_str)
        if resolved_file:
            return resolved_file, {"resolved_by": "file_system", "file_path": resolved_file, "status": "ok"}
        return s_str, {
            "resolved_by": "unresolved_file",
            "status": "error",
            "error_code": err_code or "FILE_NOT_FOUND",
            "attempted_paths": attempted,
        }

