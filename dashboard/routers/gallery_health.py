"""Router exposing Re-ID gallery dimension health and entity ground-truth diagnostics."""

from fastapi import APIRouter, Depends, HTTPException

from dashboard.dependencies import get_db
from dashboard.services.gallery_health_service import inspect_gallery_health
from dashboard.services.review_gallery_coupling import get_entity_ground_truth_summary

router = APIRouter(tags=["system"])


@router.get("/api/system/gallery-health")
def get_gallery_health(db=Depends(get_db)):
    """Return canonical DualModel gallery dimension health and mismatch counts."""
    return inspect_gallery_health(db)


@router.get("/api/entities/{entity_id}/ground-truth")
def get_entity_ground_truth(entity_id: int, db=Depends(get_db)):
    """Return consolidated versions, locked anchors, negative exemplars, and review decisions."""
    summary = get_entity_ground_truth_summary(db, entity_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")
    return summary
