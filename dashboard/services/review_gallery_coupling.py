"""Review <-> Gallery ground-truth coupling service (OBS-077).

Provides canonical DualModel crop embedding extraction (never 16D dummy
vectors), negative exemplar creation on review dismiss/reassign, bulk-dismiss
coupling with gallery reloads, and consolidated per-entity ground-truth
summaries for the gallery and versions modal.
"""

import logging
import os
import threading
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from dashboard.services.camera_pool_queries import snapshot_pool_streams
from intelligent_tracker.reid.factory import ReIDExtractorFactory
from intelligent_tracker.reid.profile import resolve_reid_profile

logger = logging.getLogger(__name__)

_EXTRACTOR_LOCK = threading.Lock()
_CANONICAL_EXTRACTOR: Any | None = None


def _get_canonical_extractor(cfg: dict[str, Any] | None = None) -> Any | None:
    """Resolve and cache the canonical DualModel Re-ID extractor."""
    global _CANONICAL_EXTRACTOR
    with _EXTRACTOR_LOCK:
        if _CANONICAL_EXTRACTOR is None:
            try:
                profile = resolve_reid_profile(cfg)
                _CANONICAL_EXTRACTOR = ReIDExtractorFactory.create(profile.model_name or "dual")
            except Exception as exc:
                logger.warning("Failed to initialize canonical DualModel extractor: %s", exc)
                return None
        return _CANONICAL_EXTRACTOR


def _resolve_extractor(
    matcher: Any | None = None,
    pool: Any | None = None,
    cfg: dict[str, Any] | None = None,
) -> Any | None:
    """Resolve an active Re-ID extractor from matcher, pool streams, or canonical DualModel."""
    if matcher is not None and getattr(matcher, "extractor", None) is not None:
        return matcher.extractor
    if pool is not None:
        for stream in snapshot_pool_streams(pool).values():
            ext = getattr(stream, "reid_extractor", None)
            if ext is not None:
                return ext
            gm = getattr(stream, "gallery_matcher", None)
            if gm is not None and getattr(gm, "extractor", None) is not None:
                return gm.extractor
    return _get_canonical_extractor(cfg)


def extract_review_crop_embedding(
    crop_path: str,
    *,
    matcher: Any | None = None,
    pool: Any | None = None,
    cfg: dict[str, Any] | None = None,
) -> np.ndarray | None:
    """Extract a canonical DualModel embedding from ``crop_path`` (never 16D dummy)."""
    if not crop_path or not os.path.isfile(crop_path):
        return None
    crop = cv2.imread(crop_path)
    if crop is None or crop.size == 0:
        return None
    extractor = _resolve_extractor(matcher=matcher, pool=pool, cfg=cfg)
    if extractor is None or not hasattr(extractor, "extract_crop"):
        return None
    try:
        vec = extractor.extract_crop(crop)
    except Exception as exc:
        logger.warning("Review crop embedding extraction failed for %s: %s", crop_path, exc)
        return None
    if vec is None:
        return None
    arr = np.asarray(vec, dtype=np.float32).flatten()
    return arr if arr.size > 0 else None


def record_review_dismiss_negative(
    db: Any,
    item: dict[str, Any],
    *,
    embedding: np.ndarray | None = None,
    matcher: Any | None = None,
    pool: Any | None = None,
    notes: str = "",
) -> int | None:
    """Record a negative exemplar when an operator dismisses a review item."""
    if not hasattr(db, "add_negative_exemplar"):
        return None
    emb = embedding
    if emb is None:
        emb = extract_review_crop_embedding(
            str(item.get("crop_path") or ""), matcher=matcher, pool=pool,
        )
    if emb is None:
        return None
    return db.add_negative_exemplar(
        embedding=emb,
        entity_id=item.get("suggested_entity_id"),
        label=str(item.get("suggested_name") or ""),
        crop_path=str(item.get("crop_path") or ""),
        source="review_dismiss",
        notes=notes or f"Dismissed review #{item.get('id')}",
    )


def record_review_reassign_negative(
    db: Any,
    item: dict[str, Any],
    *,
    new_entity_id: int,
    embedding: np.ndarray | None = None,
    matcher: Any | None = None,
    pool: Any | None = None,
    notes: str = "",
) -> int | None:
    """Record a negative exemplar against ``suggested_entity_id`` on reassignment."""
    if not hasattr(db, "add_negative_exemplar"):
        return None
    prior_eid = item.get("suggested_entity_id")
    if prior_eid is None or int(prior_eid) == int(new_entity_id):
        return None
    emb = embedding
    if emb is None:
        emb = extract_review_crop_embedding(
            str(item.get("crop_path") or ""), matcher=matcher, pool=pool,
        )
    if emb is None:
        return None
    return db.add_negative_exemplar(
        embedding=emb,
        entity_id=int(prior_eid),
        label=str(item.get("suggested_name") or ""),
        crop_path=str(item.get("crop_path") or ""),
        source="review_reassign",
        notes=notes or f"Reassigned review #{item.get('id')} to entity #{new_entity_id}",
    )


def _fetch_bulk_dismiss_targets(
    db: Any,
    *,
    item_ids: list[int] | None,
    status: str | None,
    matched: str | None,
    reason: str | None,
) -> list[dict[str, Any]]:
    """Resolve the list of review items targeted by a bulk-dismiss request."""
    if item_ids:
        targets = []
        for rid in item_ids:
            row = db.get_review_item(int(rid))
            if row and row.get("status") != "dismissed":
                targets.append(row)
        return targets
    return list(
        db.list_review_items(
            status=status or "pending",
            limit=500,
            offset=0,
            matched=matched,
            reason=reason,
        )
    )


def _bind_confidence_engine(al_mgr: Any, confidence_engine: Any) -> None:
    """Attach ``confidence_engine`` to ``al_mgr`` and its actions delegate when unset."""
    if confidence_engine is None or getattr(al_mgr, "confidence_engine", None) is not None:
        return
    try:
        al_mgr.confidence_engine = confidence_engine
        if hasattr(al_mgr, "_actions"):
            al_mgr._actions.confidence_engine = confidence_engine
    except Exception:
        pass


def bulk_dismiss_with_coupling(
    db: Any,
    al_mgr: Any,
    *,
    item_ids: list[int] | None = None,
    status: str | None = "pending",
    matched: str | None = None,
    reason: str | None = None,
    reviewer: str = "operator",
    pool: Any | None = None,
    request: Any | None = None,
    reload_galleries: Callable[..., Any] | None = None,
    confidence_engine: Any | None = None,
) -> dict[str, Any]:
    """Bulk-dismiss items with per-item negative exemplar + confidence coupling."""
    _bind_confidence_engine(al_mgr, confidence_engine)
    targets = _fetch_bulk_dismiss_targets(
        db, item_ids=item_ids, status=status, matched=matched, reason=reason,
    )
    dismissed = 0
    negatives_created = 0
    for item in targets:
        res = al_mgr.dismiss_candidate(item_id=int(item["id"]), notes="Bulk dismissed", reviewer=reviewer)
        if res.get("status") == "dismissed":
            dismissed += 1
            negatives_created += int(res.get("negative_exemplar_id") is not None)
    if negatives_created > 0:
        if reload_galleries is not None:
            reload_galleries(conn=request)
        elif pool is not None and hasattr(pool, "reload_all_galleries"):
            pool.reload_all_galleries()
    return {
        "dismissed": dismissed,
        "negatives_created": negatives_created,
        "total_pending": db.count_review_items(status="pending"),
    }


def _serialize_anchor_signature(sig: dict[str, Any]) -> dict[str, Any]:
    """Serialize an entity signature row without raw numpy arrays."""
    emb = sig.get("embedding")
    dim = int(emb.size) if isinstance(emb, np.ndarray) else 0
    return {
        "id": sig.get("id"),
        "entity_id": sig.get("entity_id"),
        "is_anchor": bool(sig.get("is_anchor", 0)),
        "locked": bool(sig.get("locked", 0)),
        "crop_path": sig.get("crop_path") or "",
        "dim": dim,
        "created_at": sig.get("created_at") or "",
    }


def _serialize_negative_exemplar(neg: dict[str, Any]) -> dict[str, Any]:
    """Serialize a negative exemplar row without raw numpy arrays."""
    emb = neg.get("embedding")
    if isinstance(emb, np.ndarray):
        dim = int(emb.size)
    elif isinstance(emb, (list, tuple)):
        dim = len(emb)
    else:
        dim = int(neg.get("dim") or 0)
    out = {
        k: v
        for k, v in neg.items()
        if k not in ("embedding", "feature_vector") and not (hasattr(v, "shape") and hasattr(v, "dtype"))
    }
    out["dim"] = dim
    return out


def _serialize_descriptor_version(ver: dict[str, Any]) -> dict[str, Any]:
    """Serialize a descriptor version row without raw numpy arrays (TRC-021)."""
    emb = ver.get("embedding")
    if emb is None:
        emb = ver.get("feature_vector")
    if isinstance(emb, np.ndarray):
        dim = int(emb.size)
    elif isinstance(emb, (list, tuple)):
        dim = len(emb)
    else:
        dim = int(ver.get("dim") or 0)
    out = {
        k: v
        for k, v in ver.items()
        if k not in ("embedding", "feature_vector") and not (hasattr(v, "shape") and hasattr(v, "dtype"))
    }
    out["dim"] = dim
    return out


def get_entity_ground_truth_summary(db: Any, entity_id: int) -> dict[str, Any] | None:
    """Combine versions, anchors, negative exemplars, and review decisions for an entity."""
    entity = db.get_entity(entity_id)
    if not entity:
        return None
    sigs = db.get_signatures(entity_id=entity_id)
    anchors = [_serialize_anchor_signature(s) for s in sigs if s.get("is_anchor")]
    raw_versions = db.get_descriptor_versions(entity_id) if hasattr(db, "get_descriptor_versions") else []
    versions = [_serialize_descriptor_version(dict(v)) for v in raw_versions]
    raw_negatives = db.get_negative_exemplars(entity_id=entity_id) if hasattr(db, "get_negative_exemplars") else []
    negatives = [_serialize_negative_exemplar(n) for n in raw_negatives]
    all_decisions = db.list_review_decisions(include_undone=True, limit=200) if hasattr(db, "list_review_decisions") else []
    entity_decisions = [
        d for d in all_decisions
        if entity_id in (d.get("prior_entity_id"), d.get("new_entity_id"), d.get("created_entity_id"))
    ]
    return {
        "entity": dict(entity),
        "versions": versions,
        "anchors": anchors,
        "negatives": negatives,
        "review_decisions": entity_decisions,
        "counts": {
            "signature_count": len(sigs),
            "anchor_count": len(anchors),
            "version_count": len(versions),
            "negative_count": len(negatives),
            "decision_count": len(entity_decisions),
        },
    }


def enrich_entity_summaries_with_ground_truth(
    db: Any, entities: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach ``anchor_count`` and ``negative_count`` to ``/entities`` summary dicts."""
    neg_counts: dict[int, int] = {}
    if hasattr(db, "get_negative_exemplars"):
        for neg in db.get_negative_exemplars():
            eid = neg.get("entity_id")
            if eid is not None:
                neg_counts[int(eid)] = neg_counts.get(int(eid), 0) + 1
    for ent in entities:
        eid = int(ent["id"])
        sigs = db.get_signatures(entity_id=eid)
        ent["anchor_count"] = sum(1 for s in sigs if s.get("is_anchor"))
        ent["negative_count"] = neg_counts.get(eid, 0)
    return entities
