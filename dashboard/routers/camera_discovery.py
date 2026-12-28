"""Compact ONVIF SOAP Device Probing API Router."""

import asyncio
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from intelligent_tracker.discovery.onvif_soap import probe_onvif_device_details

router = APIRouter(tags=["Cameras & VMS"])


class OnvifProbeRequest(BaseModel):
    """Request payload for stdlib ONVIF SOAP device & stream URI discovery."""

    xaddr: str = Field(..., min_length=1, description="ONVIF device_service HTTP/HTTPS endpoint")
    username: str = Field("", description="Optional ONVIF username")
    password: str = Field("", description="Optional ONVIF password (never echoed or logged)")
    timeout: float = Field(3.0, ge=0.5, le=10.0, description="Per-request SOAP timeout in seconds")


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
