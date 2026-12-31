"""Compact ONVIF SOAP Device Probing & LAN IP-Rebind API Router."""

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from dashboard.dependencies import get_camera_pool
from dashboard.services.camera_rebind_service import discover_rebind_candidates, rebind_camera_ip
from intelligent_tracker.discovery.onvif_soap import probe_onvif_device_details

router = APIRouter(tags=["Cameras & VMS"])


class OnvifProbeRequest(BaseModel):
    """Request payload for stdlib ONVIF SOAP device & stream URI discovery."""

    xaddr: str = Field(..., min_length=1, description="ONVIF device_service HTTP/HTTPS endpoint")
    username: str = Field("", description="Optional ONVIF username")
    password: str = Field("", description="Optional ONVIF password (never echoed or logged)")
    timeout: float = Field(3.0, ge=0.5, le=10.0, description="Per-request SOAP timeout in seconds")


class DiscoverRebindRequest(BaseModel):
    """Request payload for discovering moved-IP candidates for an offline network camera."""

    active_verify: bool = Field(False, description="Opt-in active credential verification against /24 candidates")
    max_hosts: int = Field(32, ge=1, le=254, description="Maximum /24 neighbor hosts to check when active_verify=True")
    timeout: float = Field(1.5, ge=0.2, le=5.0, description="Bounded probe timeout in seconds")


class RebindIpRequest(BaseModel):
    """Request payload for atomically rebinding a camera's IP/port."""

    new_ip: str = Field(..., min_length=1, description="New IPv4/IPv6 address or hostname")
    new_port: Optional[int] = Field(None, ge=1, le=65535, description="Optional replacement port")
    details: Optional[dict[str, Any]] = Field(None, description="Optional discovery identity metadata to merge")
    probe_first: bool = Field(False, description="Verify connectivity before persisting the new IP")


@router.post("/api/cameras/onvif/probe")
async def probe_onvif_route(req: OnvifProbeRequest) -> dict[str, Any]:
    """Query ONVIF GetDeviceInformation, GetCapabilities, GetProfiles, and GetStreamUri."""
    return await asyncio.to_thread(
        probe_onvif_device_details,
        xaddr=req.xaddr,
        username=req.username,
        password=req.password,
        timeout=req.timeout,
    )


@router.post("/api/cameras/{camera_id}/discover-rebind")
async def discover_rebind_route(
    camera_id: str,
    req: DiscoverRebindRequest,
    pool: Any = Depends(get_camera_pool),
) -> JSONResponse:
    """Find moved-IP candidates for an offline network camera (active probe opt-in)."""
    status, body = await asyncio.to_thread(
        discover_rebind_candidates,
        pool,
        camera_id,
        active_verify=req.active_verify,
        max_hosts=req.max_hosts,
        timeout_s=req.timeout,
    )
    return JSONResponse(status_code=status, content=body)


@router.post("/api/cameras/{camera_id}/rebind-ip")
async def rebind_ip_route(
    camera_id: str,
    req: RebindIpRequest,
    pool: Any = Depends(get_camera_pool),
) -> JSONResponse:
    """Atomically rebind a camera IP/port while preserving ID, secrets, zones, and hubs."""
    status, body = await asyncio.to_thread(
        rebind_camera_ip,
        pool,
        camera_id,
        req.new_ip,
        new_port=req.new_port,
        details=req.details,
        probe_first=req.probe_first,
    )
    return JSONResponse(status_code=status, content=body)
