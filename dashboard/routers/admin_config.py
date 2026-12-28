"""Admin-Only Centralized YAML Configuration, Profile Switching & Guarded Wipe Router (ADR-24)."""

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from dashboard.services.admin_config_service import get_admin_config_service
from dashboard.services.admin_wipe_service import WipeConflictError

router = APIRouter(prefix="/api/admin", tags=["admin"])


class AdminConfigUpdate(BaseModel):
    active_profile: str | None = None
    dvr: dict[str, Any] | None = None
    auth: dict[str, Any] | None = None
    enterprise_hub: dict[str, Any] | None = None


class ProfileSwitchRequest(BaseModel):
    profile: str


class SelectiveWipeRequest(BaseModel):
    scopes: list[str] = Field(default_factory=list)
    confirm_token: str = ""


@router.get("/config")
async def get_admin_config() -> dict[str, Any]:
    """Return validated YAML operational settings and masked secret status."""
    return get_admin_config_service().get_settings()


@router.put("/config")
async def update_admin_config(payload: AdminConfigUpdate) -> dict[str, Any]:
    """Validate, persist, and live-propagate centralized operational settings."""
    patch = payload.model_dump(exclude_none=True)
    try:
        return get_admin_config_service().update_settings(patch)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@router.post("/profile")
async def switch_admin_profile(payload: ProfileSwitchRequest) -> dict[str, Any]:
    """Switch active configuration profile (default, demo, retail, alert_demo)."""
    try:
        return get_admin_config_service().switch_profile(payload.profile)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@router.post("/wipe")
async def wipe_admin_data(payload: SelectiveWipeRequest, request: Request) -> dict[str, Any]:
    """Guarded selective wipe of custom data scopes (requires confirm_token='WIPE')."""
    db = getattr(request.app.state, "db", None)
    try:
        return await asyncio.to_thread(
            get_admin_config_service().wipe_custom_data,
            payload.scopes,
            payload.confirm_token,
            db=db,
        )
    except WipeConflictError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
