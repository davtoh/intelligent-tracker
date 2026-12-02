"""REST API Router for Alert Promotion Rules & Global Alert Policy Settings."""

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from dashboard.dependencies import get_db
from dashboard.services import alert_promotion_service as svc
from intelligent_tracker.database import TrackerDB

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


class AlertRuleCreateRequest(BaseModel):
    """Payload for creating an alert promotion rule."""

    name: str = Field(..., min_length=1, max_length=120)
    enabled: bool = True
    event_type: str = ""
    zone_id: str = ""
    camera_id: str = ""
    category: str = ""
    entity_id: str = ""
    entity_name: str = ""
    min_dwell_time: float | None = Field(default=None, ge=0.0)
    target_severity: str = "warning"
    promote_to_alert: bool = True
    add_tags: str = ""


class AlertRuleUpdateRequest(BaseModel):
    """Payload for updating an existing alert promotion rule."""

    name: str | None = None
    enabled: bool | None = None
    event_type: str | None = None
    zone_id: str | None = None
    camera_id: str | None = None
    category: str | None = None
    entity_id: str | None = None
    entity_name: str | None = None
    min_dwell_time: float | None = Field(default=None, ge=0.0)
    target_severity: str | None = None
    promote_to_alert: bool | None = None
    add_tags: str | None = None


class AlertPolicyUpdateRequest(BaseModel):
    """Payload for updating global alert policy settings."""

    dwell_override: float | None = Field(default=None, ge=0.0)
    alert_sensitivity: float | None = Field(default=None, ge=0.0, le=10.0)
    quiet_hours: dict[str, Any] | None = None
    alarm_min_severity: str | None = None
    extra: dict[str, Any] | None = None


@router.get("/rules")
async def list_alert_rules(enabled_only: bool = False, db: TrackerDB = Depends(get_db)):
    """List persisted alert promotion rules."""
    rules = await asyncio.to_thread(db.list_alert_rules, enabled_only=enabled_only)
    return {"rules": rules}


@router.post("/rules", status_code=201)
async def create_alert_rule(req: AlertRuleCreateRequest, request: Request, db: TrackerDB = Depends(get_db)):
    """Create a new alert promotion rule and reload the live engine."""
    try:
        rule = await asyncio.to_thread(svc.create_rule, db, request, req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"rule": rule}


@router.put("/rules/{rule_id}")
async def update_alert_rule(
    rule_id: int, req: AlertRuleUpdateRequest, request: Request, db: TrackerDB = Depends(get_db)
):
    """Update an existing alert promotion rule and reload the live engine."""
    payload = req.model_dump(exclude_unset=True)
    try:
        rule = await asyncio.to_thread(svc.update_rule, db, request, rule_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if rule is None:
        raise HTTPException(status_code=404, detail=f"Alert rule {rule_id} not found")
    return {"rule": rule}


@router.delete("/rules/{rule_id}")
async def delete_alert_rule(rule_id: int, request: Request, db: TrackerDB = Depends(get_db)):
    """Delete an alert promotion rule and reload the live engine."""
    deleted = await asyncio.to_thread(svc.delete_rule, db, request, rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Alert rule {rule_id} not found")
    return {"deleted": True, "rule_id": rule_id}


@router.get("/policy")
async def get_alert_policy(db: TrackerDB = Depends(get_db)):
    """Return global alert policy settings."""
    policy = await asyncio.to_thread(svc.get_policy, db)
    return {"policy": policy}


@router.put("/policy")
async def update_alert_policy(req: AlertPolicyUpdateRequest, request: Request, db: TrackerDB = Depends(get_db)):
    """Update global alert policy settings and sync WorldGraph.update_policy()."""
    payload = req.model_dump(exclude_unset=True)
    try:
        policy = await asyncio.to_thread(svc.update_policy, db, request, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"policy": policy}
