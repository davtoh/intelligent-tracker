#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Intelligent Tracker - Multi-HUB Overlay Schemas & Defaults (OBS-119, OBS-121, OBS-122).

Defines validated Pydantic schemas and default registry entries for camera HUB overlays
(`canvas_hub`, `bev_hub`, `preview_hub`, and user-defined `custom_*` HUBs).
"""

import copy
import re
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field, field_validator

VALID_DISPLAY_TYPES = ("title", "label", "tag")
VALID_HUB_KINDS = ("canvas_hub", "bev_hub", "preview_hub", "custom")
BUILTIN_HUB_IDS = frozenset({"canvas_hub", "bev_hub", "preview_hub"})
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_HUB_STYLE: Dict[str, Any] = {
    "bg_color": "#0f172a",
    "bg_opacity": 0.8,
    "text_color": "#f8fafc",
}

DEFAULT_HUBS: Dict[str, Dict[str, Any]] = {
    "canvas_hub": {
        "id": "canvas_hub",
        "kind": "canvas_hub",
        "label": "Canvas HUB",
        "display_type": "title",
        "x": 0.02,
        "y": 0.02,
        "anchor": "top-left",
        "visible": True,
    },
    "bev_hub": {
        "id": "bev_hub",
        "kind": "bev_hub",
        "label": "BEV Minimap",
        "display_type": "label",
        "x": 0.78,
        "y": 0.68,
        "anchor": "bottom-right",
        "visible": True,
    },
    "preview_hub": {
        "id": "preview_hub",
        "kind": "preview_hub",
        "label": "Preview PiP",
        "display_type": "label",
        "x": 0.72,
        "y": 0.72,
        "anchor": "bottom-right",
        "visible": True,
    },
}


class HubStyle(BaseModel):
    """Validated visual styling options for a HUB overlay card."""

    bg_color: Optional[str] = Field(default=None, max_length=7)
    bg_opacity: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    text_color: Optional[str] = Field(default=None, max_length=7)

    @field_validator("bg_color", "text_color", mode="before")
    @classmethod
    def _validate_hex_color(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).strip().lower()
        if not cleaned:
            return None
        if not HEX_COLOR_RE.match(cleaned):
            raise ValueError(f"Invalid hex color '{value}': expected #RRGGBB")
        return cleaned


class HubOverlayItem(BaseModel):
    """Full validated descriptor for a single camera HUB overlay."""

    id: str = Field(..., min_length=1, max_length=64)
    kind: Literal["canvas_hub", "bev_hub", "preview_hub", "custom"] = "custom"
    label: str = Field("", max_length=80)
    display_type: Literal["title", "label", "tag"] = "label"
    x: float = Field(..., ge=0.0, le=1.0)
    y: float = Field(..., ge=0.0, le=1.0)
    anchor: str = Field("top-left", max_length=32)
    visible: bool = True
    style: Optional[HubStyle] = None


class HubOverlayPatch(BaseModel):
    """Partial update payload for a single HUB entry inside OverlayUpdateRequest.hubs."""

    id: Optional[str] = Field(None, min_length=1, max_length=64)
    kind: Optional[Literal["canvas_hub", "bev_hub", "preview_hub", "custom"]] = None
    label: Optional[str] = Field(None, max_length=80)
    display_type: Optional[Literal["title", "label", "tag"]] = None
    x: Optional[float] = Field(None, ge=0.0, le=1.0)
    y: Optional[float] = Field(None, ge=0.0, le=1.0)
    anchor: Optional[str] = Field(None, max_length=32)
    visible: Optional[bool] = None
    style: Optional[HubStyle] = None


def default_hubs() -> Dict[str, Dict[str, Any]]:
    """Return a fresh deep copy of the default built-in HUB overlays."""
    return copy.deepcopy(DEFAULT_HUBS)


def _merge_hub_style(existing_style: Any, patch_style: Any) -> Optional[Dict[str, Any]]:
    """Merge partial HUB style updates over existing validated style values."""
    merged: Dict[str, Any] = {}
    if isinstance(existing_style, dict):
        for key in ("bg_color", "bg_opacity", "text_color"):
            if existing_style.get(key) is not None:
                merged[key] = existing_style[key]
    if isinstance(patch_style, HubStyle):
        patch_style = patch_style.model_dump(exclude_none=True)
    if isinstance(patch_style, dict):
        for key in ("bg_color", "bg_opacity", "text_color"):
            if key in patch_style and patch_style[key] is not None:
                merged[key] = patch_style[key]
    if not merged:
        return None
    return HubStyle(**merged).model_dump(exclude_none=True)


def validate_hub_entry(
    hub_id: str,
    patch: Dict[str, Any],
    existing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate and merge a hub update dict over existing/default HUB state."""
    clean_id = str(hub_id or "").strip()
    if not clean_id or len(clean_id) > 64:
        raise ValueError("hub id must be a non-empty string (<= 64 chars)")
    if clean_id not in BUILTIN_HUB_IDS and not clean_id.startswith("custom_"):
        raise ValueError(f"Unsupported hub id '{clean_id}': use built-in id or 'custom_*'")

    base = copy.deepcopy(existing) if isinstance(existing, dict) else copy.deepcopy(
        DEFAULT_HUBS.get(clean_id, {
            "id": clean_id,
            "kind": "custom",
            "label": clean_id,
            "display_type": "label",
            "x": 0.04,
            "y": 0.14,
            "anchor": "top-left",
            "visible": True,
        })
    )
    for field_name in ("kind", "label", "display_type", "x", "y", "anchor", "visible"):
        if field_name in patch and patch[field_name] is not None:
            base[field_name] = patch[field_name]
    merged_style = _merge_hub_style(base.get("style"), patch.get("style"))
    if merged_style is not None:
        base["style"] = merged_style
    else:
        base.pop("style", None)
    base["id"] = clean_id
    base["kind"] = clean_id if clean_id in BUILTIN_HUB_IDS else "custom"
    validated = HubOverlayItem(**base)
    return validated.model_dump(exclude_none=True)
