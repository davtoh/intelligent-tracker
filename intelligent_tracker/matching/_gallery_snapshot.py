"""Atomic gallery snapshot, deduplicated reload, category masks, and batch crop helpers."""

from dataclasses import dataclass, field
import logging
import os
from typing import Any, Callable

import cv2
import numpy as np

from intelligent_tracker.reid.metrics import normalize_gallery_rows

logger = logging.getLogger(__name__)
SIGNATURE_MISMATCH_SKIP_COUNT = 0


@dataclass
class GallerySnapshot:
    """Immutable snapshot of vectorized persistent gallery arrays and metadata."""

    gallery_matrix: np.ndarray
    gallery_entity_ids: list[int]
    gallery_names: list[str]
    gallery_categories: list[str]
    entity_avatars: dict[int, str]
    negative_matrix: np.ndarray
    negative_entity_ids: list[int | None]
    negative_labels: list[str]
    pre_normalized: bool = False
    _mask_cache: dict[tuple[str, tuple[str, ...] | None], np.ndarray] = field(default_factory=dict)


def empty_gallery_snapshot() -> GallerySnapshot:
    """Return an empty gallery snapshot with zero-row float32 matrices."""
    empty_mat = np.empty((0, 0), dtype=np.float32)
    return GallerySnapshot(
        gallery_matrix=empty_mat,
        gallery_entity_ids=[],
        gallery_names=[],
        gallery_categories=[],
        entity_avatars={},
        negative_matrix=empty_mat.copy(),
        negative_entity_ids=[],
        negative_labels=[],
        pre_normalized=False,
    )


def _crop_path_to_avatar_url(crop_path: str | None) -> str | None:
    """Normalize a stored signature crop path into an HTTP-servable ``/crops/<file>`` URL."""
    raw = str(crop_path or "").strip()
    if not raw:
        return None
    if raw.startswith(("/", "http://", "https://", "data:")):
        return raw
    return f"/crops/{os.path.basename(raw.replace(chr(92), '/'))}"


def avatars_from_signatures(sigs: list[dict[str, Any]] | None) -> dict[int, str]:
    """Build ``{entity_id: avatar_url}`` lookup from already-fetched signature rows."""
    avatars: dict[int, str] = {}
    for sig in sigs or ():
        eid = sig.get("entity_id")
        url = _crop_path_to_avatar_url(sig.get("crop_path"))
        if eid is None or not url:
            continue
        if int(eid) not in avatars or int(sig.get("is_anchor") or 0) == 1:
            avatars[int(eid)] = url
    return avatars


def recompute_mismatched_from_sigs(
    db: Any, extractor: Any, expected_dim: int, sigs: list[dict[str, Any]] | None
) -> bool:
    """Recompute mismatched signature embeddings from ``crop_path`` using pre-fetched rows."""
    if db is None or extractor is None or not sigs or not hasattr(db, "update_entity_signature"):
        return False
    global SIGNATURE_MISMATCH_SKIP_COUNT
    updated = False
    for sig in sigs:
        emb = sig.get("embedding")
        dim = int(emb.shape[0]) if hasattr(emb, "shape") and emb.ndim == 1 else (int(emb.size) if hasattr(emb, "size") else 0)
        if dim != expected_dim:
            crop_path = str(sig.get("crop_path") or "").strip()
            if not crop_path or not os.path.exists(crop_path):
                SIGNATURE_MISMATCH_SKIP_COUNT += 1
                logger.warning(
                    "Skipping mismatched signature id=%s (dim=%d, expected=%d): crop missing",
                    sig.get("id"), dim, expected_dim,
                )
                continue
            try:
                crop = cv2.imread(crop_path)
                if crop is None or getattr(crop, "size", 0) == 0:
                    continue
                new_vec = extractor.extract_crop(crop)
                if hasattr(new_vec, "shape") and int(new_vec.shape[0]) == expected_dim and float(np.linalg.norm(new_vec)) > 1e-7:
                    db.update_entity_signature(int(sig["id"]), embedding=new_vec)
                    updated = True
            except Exception as exc:
                logger.debug("Signature recompute skipped for id=%s: %s", sig.get("id"), exc)
    return updated


def build_gallery_snapshot(db: Any, extractor: Any) -> tuple[GallerySnapshot, list[dict[str, Any]]]:
    """Fetch DB signatures once, recompute mismatches if needed, and build a GallerySnapshot."""
    if db is None:
        return empty_gallery_snapshot(), []
    expected_dim = getattr(extractor, "embedding_dim", None)
    sigs: list[dict[str, Any]] = []
    if hasattr(db, "get_signatures"):
        try:
            sigs = list(db.get_signatures() or ())
        except Exception:
            sigs = []
    if expected_dim is not None and extractor is not None:
        recompute_mismatched_from_sigs(db, extractor, int(expected_dim), sigs)
    mat, ids, names, categories = db.get_gallery_embeddings(expected_dim=expected_dim)
    neg_mat = np.empty((0, 0), dtype=np.float32)
    neg_ids: list[int | None] = []
    neg_labels: list[str] = []
    if hasattr(db, "get_negative_embeddings"):
        raw_neg_mat, neg_ids, neg_labels = db.get_negative_embeddings(expected_dim=expected_dim)
        neg_mat = normalize_gallery_rows(raw_neg_mat)
    snap = GallerySnapshot(
        gallery_matrix=normalize_gallery_rows(mat),
        gallery_entity_ids=list(ids),
        gallery_names=list(names),
        gallery_categories=list(categories),
        entity_avatars=avatars_from_signatures(sigs),
        negative_matrix=neg_mat,
        negative_entity_ids=list(neg_ids),
        negative_labels=list(neg_labels),
        pre_normalized=True,
    )
    return snap, sigs


def apply_snapshot_to_matcher(matcher: Any, snap: GallerySnapshot) -> None:
    """Atomically swap matcher snapshot and mirror public gallery attributes under lock."""
    with matcher._gallery_lock:
        matcher._snapshot = snap
        matcher.gallery_matrix = snap.gallery_matrix
        matcher.gallery_entity_ids = snap.gallery_entity_ids
        matcher.gallery_names = snap.gallery_names
        matcher.gallery_categories = snap.gallery_categories
        matcher.entity_avatars = snap.entity_avatars
        matcher.negative_matrix = snap.negative_matrix
        matcher.negative_entity_ids = snap.negative_entity_ids
        matcher.negative_labels = snap.negative_labels
        matcher._gallery_pre_normalized = snap.pre_normalized


def get_cached_category_mask(
    snap: GallerySnapshot,
    track_label: str,
    allowed_cats: list[str] | None,
    compat_fn: Callable[[str | None, str | None], bool],
) -> np.ndarray:
    """Return memoized boolean compatibility mask for ``(track_label, allowed_cats)``."""
    t_key = str(track_label or "object").strip().lower()
    allowed_key = tuple(sorted({str(c).strip().lower() for c in allowed_cats if str(c).strip()})) if allowed_cats else None
    cache_key = (t_key, allowed_key)
    cached = snap._mask_cache.get(cache_key)
    if cached is not None:
        return cached
    mask = np.array([compat_fn(t_key, c) for c in snap.gallery_categories], dtype=bool)
    if allowed_key:
        allowed_set = set(allowed_key)
        cat_mask = np.array([str(c or "").strip().lower() in allowed_set for c in snap.gallery_categories], dtype=bool)
        mask = mask & cat_mask
    snap._mask_cache[cache_key] = mask
    return mask


def extract_track_features_batch(
    extractor: Any, frame: np.ndarray, ready_tracks: list[Any],
) -> dict[int, np.ndarray]:
    """Batch-extract embeddings for ``ready_tracks`` when ``extractor.extract_crops`` is present."""
    if not ready_tracks or extractor is None:
        return {}
    batch_fn = getattr(type(extractor), "extract_crops", None)
    if not callable(batch_fn):
        return {}
    ih, iw = frame.shape[:2]
    crops: list[np.ndarray] = []
    tids: list[int] = []
    for trk in ready_tracks:
        x, y, w, h = (int(v) for v in trk.bbox)
        x1, y1 = max(0, min(x, iw - 1)), max(0, min(y, ih - 1))
        x2, y2 = max(x1 + 1, min(x + w, iw)), max(y1 + 1, min(y + h, ih))
        crops.append(frame[y1:y2, x1:x2])
        tids.append(int(trk.track_id))
    vecs = batch_fn(extractor, crops)
    if not isinstance(vecs, (list, tuple)) or len(vecs) != len(tids):
        return {}
    return dict(zip(tids, vecs))
