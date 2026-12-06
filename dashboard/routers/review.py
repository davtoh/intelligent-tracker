#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Review Queue, Bidirectional Video Studio Sync & Reversible Audit Router.

Exposes ``/api/review/*`` endpoints with reversible ``review_decisions``
audit trails and bidirectional synchronization to ``video_runs``.
"""

import asyncio
import os
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from dashboard.dependencies import (
    get_active_learning_mgr,
    get_camera_pool,
    get_db,
    reload_all_galleries,
)
from dashboard.schemas import (
    ReviewConfirmRequest,
    ReviewDismissRequest,
    ReviewEnrollNewRequest,
    ReviewReassignRequest,
)
from dashboard.schemas_review import (
    BulkDismissRequest,
    ReportWrongSightingRequest,
    ReviewUndoRequest,
)
from dashboard.services.category_service import ensure_known_category, resolve_rsac_for_request
from dashboard.services.reversible_review_service import (
    execute_review_action_with_audit,
    report_wrong_sighting,
    undo_review_decision,
)
from intelligent_tracker.active_learning import ActiveLearningManager
from intelligent_tracker.database import TrackerDB

router = APIRouter(tags=["Review Queue & Sync"])


def _handle_review_result(res: dict[str, Any], target_id: int) -> None:
    """Raise standard HTTP errors for not_found, already_undone, or failed actions."""
    status = res.get("status")
    if status == "not_found":
        raise HTTPException(status_code=404, detail=f"Review target {target_id} not found")
    if status == "already_undone":
        raise HTTPException(status_code=409, detail=f"Decision {target_id} was already undone")
    if status == "failed":
        raise HTTPException(status_code=400, detail="Review action failed (missing entity or invalid state)")


def _resolve_confidence_engine(al_mgr: Any, pool: Any) -> Any:
    """Resolve shared ConfidenceEngine from ActiveLearningManager or CameraPool."""
    return getattr(al_mgr, "confidence_engine", None) or getattr(pool, "confidence_engine", None)


def _to_crop_url(raw_path: Any) -> str:
    """Normalize a stored crop path into a mounted ``/crops/<basename>`` URL."""
    raw = str(raw_path or "").strip()
    if not raw:
        return ""
    if raw.startswith(("/crops/", "/static/", "http://", "https://", "data:")):
        return raw
    base = os.path.basename(raw.replace("\\", "/"))
    return f"/crops/{base}" if base else ""


def _enrich_review_item(item: dict[str, Any], db: TrackerDB) -> dict[str, Any]:
    """Attach normalized ``crop_url`` / ``image_url`` with entity avatar fallback."""
    enriched = dict(item)
    crop_url = _to_crop_url(enriched.get("crop_url") or enriched.get("crop_path"))
    avatar_url = ""
    ent_id = enriched.get("suggested_entity_id") or enriched.get("matched_entity_id")
    if not crop_url and ent_id and hasattr(db, "get_signatures"):
        for sig in db.get_signatures(entity_id=int(ent_id)):
            cand = _to_crop_url(sig.get("crop_path"))
            if cand:
                avatar_url = cand
                break
    resolved = crop_url or avatar_url
    if resolved:
        enriched["crop_url"] = resolved
        enriched["image_url"] = resolved
    if avatar_url:
        enriched["avatar_url"] = avatar_url
    return enriched


def _fetch_review_queue_page(
    db: TrackerDB, status: str, limit: int, offset: int,
    matched: str | None, reason: str | None, sort: str,
) -> dict[str, Any]:
    """Fetch paginated review items along with filtered and pending totals."""
    raw_items = db.list_review_items(
        status=status, limit=limit, offset=offset, matched=matched, reason=reason, sort=sort,
    )
    items = [_enrich_review_item(row, db) for row in raw_items]
    total = db.count_review_items(status=status, matched=matched, reason=reason)
    total_pending = db.count_review_items(status="pending")
    return {
        "status": "success",
        "count": len(items),
        "total": total,
        "total_pending": total_pending,
        "offset": offset,
        "limit": limit,
        "items": items,
    }


@router.get("/api/review/queue")
async def list_review_queue(
    status: str = Query("pending"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    matched: str | None = Query(default=None),
    reason: str | None = Query(default=None),
    sort: str = Query("newest"),
    db: TrackerDB = Depends(get_db),
) -> dict[str, Any]:
    """List active learning review items with pagination, filters, and totals."""
    return await asyncio.to_thread(
        _fetch_review_queue_page, db, status, limit, offset, matched, reason, sort,
    )


@router.post("/api/review/bulk-dismiss")
async def bulk_dismiss_review_queue(
    request: Request,
    req: BulkDismissRequest | None = Body(default=None),
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Bulk-dismiss review queue candidates with negative-exemplar & confidence coupling."""
    from dashboard.services.review_gallery_coupling import bulk_dismiss_with_coupling

    payload = req or BulkDismissRequest()
    res = await asyncio.to_thread(
        bulk_dismiss_with_coupling,
        db, al_mgr,
        item_ids=payload.item_ids, status=payload.status, matched=payload.matched,
        reason=payload.reason, reviewer=payload.reviewer, pool=pool, request=request,
        reload_galleries=reload_all_galleries,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
    )
    return {"status": "success", **res}


@router.get("/api/review/decisions")
async def list_review_decisions(
    review_id: int | None = Query(default=None),
    include_undone: bool = Query(default=True),
    limit: int = Query(50, ge=1, le=200),
    db: TrackerDB = Depends(get_db),
) -> dict[str, Any]:
    """List audited active learning review decisions."""
    items = await asyncio.to_thread(
        db.list_review_decisions, review_id=review_id, include_undone=include_undone, limit=limit,
    )
    return {"status": "success", "count": len(items), "decisions": items}


@router.post("/api/review/decisions/{decision_id}/undo")
async def undo_review_decision_endpoint(
    decision_id: int,
    request: Request,
    req: ReviewUndoRequest | None = Body(default=None),
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Undo a specific ``review_decisions`` record by ID."""
    res = await asyncio.to_thread(
        undo_review_decision, db, decision_id=decision_id,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
        pool=pool, request=request, reload_galleries=reload_all_galleries,
        undone_by=(req.reviewer if req else "operator"),
    )
    _handle_review_result(res, decision_id)
    return res


@router.post("/api/review/report-wrong")
async def report_wrong_sighting_endpoint(
    req: ReportWrongSightingRequest,
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Flag a false-positive sighting from ``#timeline`` into the review queue."""
    return await asyncio.to_thread(
        report_wrong_sighting,
        db,
        sighting_id=req.sighting_id,
        entity_id=req.entity_id,
        camera_id=req.camera_id,
        video_filename=req.video_filename,
        media_offset_sec=req.media_offset_sec,
        track_id=req.track_id,
        run_id=req.run_id,
        crop_path=req.crop_path,
        bbox=req.bbox,
        notes=req.notes,
        reviewer=req.reviewer,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
    )


@router.get("/api/review/{item_id}")
async def get_review_item_detail(
    item_id: int,
    db: TrackerDB = Depends(get_db),
) -> dict[str, Any]:
    """Retrieve a single review queue item."""
    item = await asyncio.to_thread(db.get_review_item, item_id)
    if not item:
        raise HTTPException(status_code=404, detail=f"Review item {item_id} not found")
    return await asyncio.to_thread(_enrich_review_item, item, db)


@router.post("/api/review/{item_id}/confirm")
async def confirm_review_item(
    item_id: int,
    request: Request,
    req: ReviewConfirmRequest | None = Body(default=None),
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Confirm a review item, record audit decision, reload galleries, and sync runs."""
    res = await asyncio.to_thread(
        execute_review_action_with_audit, db, al_mgr, action="confirm", item_id=item_id,
        request=request, reload_galleries=reload_all_galleries, pool=pool,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
        notes=(req.notes if req else None) or "",
    )
    _handle_review_result(res, item_id)
    return res


@router.post("/api/review/{item_id}/reassign")
async def reassign_review_item(
    item_id: int,
    req: ReviewReassignRequest,
    request: Request,
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Reassign a review item to another entity and sync matching ``video_runs``."""
    res = await asyncio.to_thread(
        execute_review_action_with_audit, db, al_mgr, action="reassign", item_id=item_id,
        request=request, reload_galleries=reload_all_galleries, pool=pool,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
        target_entity_id=req.target_entity_id, notes=req.notes or "",
    )
    _handle_review_result(res, item_id)
    return res


@router.post("/api/review/{item_id}/enroll-new")
async def enroll_new_review_item(
    item_id: int,
    req: ReviewEnrollNewRequest,
    request: Request,
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Enroll a review item as a new entity and sync matching ``video_runs``."""
    cat = await asyncio.to_thread(
        lambda: ensure_known_category(resolve_rsac_for_request(request, db=db), req.category)
    )
    res = await asyncio.to_thread(
        execute_review_action_with_audit, db, al_mgr, action="enroll_new", item_id=item_id,
        request=request, reload_galleries=reload_all_galleries, pool=pool,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
        name=req.name, category=cat, security_role=req.security_role or "", notes=req.notes or "",
    )
    _handle_review_result(res, item_id)
    return res


@router.post("/api/review/{item_id}/dismiss")
async def dismiss_review_item(
    item_id: int,
    request: Request,
    req: ReviewDismissRequest | None = Body(default=None),
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Dismiss a review item, record audit decision, and return sync metadata."""
    res = await asyncio.to_thread(
        execute_review_action_with_audit, db, al_mgr, action="dismiss", item_id=item_id,
        request=request, reload_galleries=reload_all_galleries, pool=pool,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
        notes=(req.notes if req else None) or "",
    )
    _handle_review_result(res, item_id)
    return res


@router.post("/api/review/{item_id}/undo")
async def undo_review_item(
    item_id: int,
    request: Request,
    req: ReviewUndoRequest | None = Body(default=None),
    al_mgr: ActiveLearningManager = Depends(get_active_learning_mgr),
    db: TrackerDB = Depends(get_db),
    pool: Any = Depends(get_camera_pool),
) -> dict[str, Any]:
    """Undo the latest active decision for a review queue item."""
    res = await asyncio.to_thread(
        undo_review_decision, db, review_id=item_id,
        confidence_engine=_resolve_confidence_engine(al_mgr, pool),
        pool=pool, request=request, reload_galleries=reload_all_galleries,
        undone_by=(req.reviewer if req else "operator"),
    )
    _handle_review_result(res, item_id)
    return res
