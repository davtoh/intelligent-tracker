"""Canonical DualModel crop extraction & negative exemplar helpers for ActiveLearningActions."""

import logging
import os
from typing import Any

import cv2
import numpy as np

from intelligent_tracker.reid.factory import ReIDExtractorFactory
from intelligent_tracker.reid.profile import resolve_canonical_reid_dim, resolve_reid_profile

logger = logging.getLogger(__name__)
_CANONICAL_REID_EXTRACTOR: Any | None = None


def get_canonical_reid_extractor() -> Any | None:
    """Resolve and cache the canonical DualModel Re-ID extractor."""
    global _CANONICAL_REID_EXTRACTOR
    if _CANONICAL_REID_EXTRACTOR is None:
        try:
            profile = resolve_reid_profile()
            _CANONICAL_REID_EXTRACTOR = ReIDExtractorFactory.create(profile.model_name or "dual")
        except Exception as exc:
            logger.warning("Canonical DualModel extractor unavailable: %s", exc)
    return _CANONICAL_REID_EXTRACTOR


def extract_canonical_crop_embedding(crop_path: str, matcher: Any | None = None) -> np.ndarray | None:
    """Load ``crop_path`` and extract embedding via matcher extractor or canonical DualModel."""
    if not crop_path or not os.path.isfile(crop_path):
        return None
    crop = cv2.imread(crop_path)
    if crop is None or crop.size == 0:
        return None
    ext = getattr(matcher, "extractor", None) or get_canonical_reid_extractor()
    return ext.extract_crop(crop) if ext is not None and hasattr(ext, "extract_crop") else None


def fallback_canonical_embedding(matcher: Any | None = None) -> np.ndarray:
    """Return a unit-norm canonical-dimension vector when a crop image is missing on disk."""
    ext = getattr(matcher, "extractor", None) or get_canonical_reid_extractor()
    dim = resolve_canonical_reid_dim(ext)
    return np.ones(dim, dtype=np.float32) / float(np.sqrt(dim))


def record_negative_if_available(
    db: Any, matcher: Any | None, entity_id: int | None,
    embedding: np.ndarray | None, item: dict[str, Any], source: str, notes: str,
) -> int | None:
    """Persist a negative exemplar for a review crop and reload matcher gallery if active."""
    if embedding is None or not hasattr(db, "add_negative_exemplar"):
        return None
    neg_id = db.add_negative_exemplar(
        embedding=embedding, entity_id=entity_id, label=str(item.get("suggested_name") or ""),
        crop_path=str(item.get("crop_path") or ""), source=source, notes=notes,
    )
    if matcher and hasattr(matcher, "reload_gallery"):
        matcher.reload_gallery()
    return neg_id
