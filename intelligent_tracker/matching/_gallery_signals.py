"""Confidence signal extraction and periodic sighting FTS indexing helpers for GalleryMatcher."""

import logging
from typing import Any, Optional

import numpy as np

from intelligent_tracker.matching.types import EntityIdentifiedEvent
from intelligent_tracker.tracker import Track

logger = logging.getLogger(__name__)


def _clamp01(value: float) -> float:
    """Clamp floating-point score cleanly into [0.0, 1.0]."""
    return max(0.0, min(1.0, float(value)))


def _safe_cosine(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    """Compute non-negative cosine similarity for two 1D embedding slices."""
    norm_a = float(np.linalg.norm(vec_a))
    norm_b = float(np.linalg.norm(vec_b))
    if norm_a <= 1e-7 or norm_b <= 1e-7:
        return 0.0
    return _clamp01(float(np.dot(vec_a, vec_b)) / (norm_a * norm_b))


def compute_reid_ambiguity(
    similarities: np.ndarray,
    best_idx: int,
    entity_ids: Optional[list[int]] = None,
    margin_scale: float = 0.20,
) -> float:
    """Compute top-1 vs rival entity ambiguity in [0.0, 1.0] from gallery similarities."""
    if similarities.size <= 1 or margin_scale <= 0.0:
        return 0.0

    best_score = float(similarities[best_idx])
    best_eid = entity_ids[best_idx] if entity_ids and best_idx < len(entity_ids) else None

    rival_scores = [
        float(similarities[idx])
        for idx in range(int(similarities.size))
        if idx != best_idx and (best_eid is None or not entity_ids or entity_ids[idx] != best_eid)
    ]
    if not rival_scores:
        return 0.0

    second_best = max(0.0, max(rival_scores))
    margin = max(0.0, best_score - second_best)
    return _clamp01(1.0 - (margin / float(margin_scale)))


def compute_modality_scores(
    extractor: Any,
    query_vec: np.ndarray,
    gallery_vec: np.ndarray,
    visual_similarity: float,
) -> tuple[float, float]:
    """Compute (face_score, body_score) from dual extractors or fall back to body-only similarity."""
    primary = getattr(extractor, "primary_extractor", None)
    face = getattr(extractor, "face_extractor", None)
    if primary is not None and face is not None:
        p_dim = int(getattr(primary, "embedding_dim", 0) or 0)
        f_dim = int(getattr(face, "embedding_dim", 0) or 0)
        if p_dim > 0 and f_dim > 0 and query_vec.shape[0] >= p_dim + f_dim and gallery_vec.shape[0] >= p_dim + f_dim:
            body_score = _safe_cosine(query_vec[:p_dim], gallery_vec[:p_dim])
            face_score = _safe_cosine(query_vec[p_dim : p_dim + f_dim], gallery_vec[p_dim : p_dim + f_dim])
            return face_score, body_score
    return 0.0, _clamp01(visual_similarity)


def compute_topology_prior_signal(
    matched_prior: Any | None,
    raw_similarity: float,
    boosted_similarity: float,
) -> float:
    """Return normalized [0.0, 1.0] spatial topology prior strength for confidence calibration."""
    if matched_prior is None:
        return 0.0
    delta = max(0.0, float(boosted_similarity) - float(raw_similarity))
    boost = float(getattr(matched_prior, "prior_boost", 0.0) or 0.0)
    prob = float(getattr(matched_prior, "probability", 0.0) or 0.0)
    return _clamp01(max(delta, boost) if max(delta, boost) > 0.0 else prob)


def apply_track_confidence_signals(
    track: Track,
    *,
    extractor: Any,
    query_vec: np.ndarray,
    gallery_matrix: np.ndarray,
    gallery_entity_ids: list[int],
    similarities: np.ndarray,
    raw_similarities: Optional[np.ndarray],
    matched_priors: dict[int, Any],
    best_idx: int,
) -> None:
    """Attach face_score, body_score, topology_prior, and reid_ambiguity onto Track."""
    boosted = float(similarities[best_idx])
    raw_sim = float(raw_similarities[best_idx]) if raw_similarities is not None else boosted
    face_score, body_score = compute_modality_scores(extractor, query_vec, gallery_matrix[best_idx], raw_sim)
    setattr(track, "face_score", face_score)
    setattr(track, "body_score", body_score)
    setattr(track, "topology_prior", compute_topology_prior_signal(matched_priors.get(best_idx), raw_sim, boosted))
    setattr(track, "reid_ambiguity", compute_reid_ambiguity(similarities, best_idx, gallery_entity_ids))


def _resolve_media_fields(
    matcher: Any, video_filename: str, media_offset_sec: float | None, timestamp: float
) -> tuple[str, float]:
    """Resolve video_filename and media_offset_sec for offline or live sightings."""
    resolved_video = str(video_filename or getattr(matcher, "video_filename", "") or "").strip()
    stored_offset = getattr(matcher, "current_media_offset_sec", None)
    resolved_offset = (
        float(media_offset_sec)
        if media_offset_sec is not None
        else (
            float(stored_offset)
            if resolved_video and stored_offset is not None
            else (float(timestamp) if resolved_video else 0.0)
        )
    )
    return resolved_video, resolved_offset


def _index_periodic_sighting_fts(
    matcher: Any,
    *,
    entity_id: int,
    name: str,
    category: str,
    track_id: int,
    source: str,
    zone_id: str,
    confidence: float,
    timestamp: float,
    video_filename: str,
    media_offset_sec: float,
    run_id: str = "",
) -> None:
    """Index a periodic sighting into EventFTSIndex if wired on matcher."""
    fts_index = getattr(matcher, "fts_index", None)
    if fts_index is None:
        return
    meta: dict[str, Any] = {"track_id": track_id}
    if run_id:
        meta["run_id"] = run_id
    try:
        fts_index.index_sighting(
            entity_id=entity_id, entity_name=name, category=category,
            camera_id=source, zone_id=zone_id, confidence=confidence,
            timestamp=timestamp, metadata=meta,
            video_filename=video_filename, media_offset_sec=media_offset_sec,
        )
    except Exception as exc:
        logger.debug("Periodic sighting FTS indexing skipped: %s", exc)


def _save_sighting_crop(
    matcher: Any, frame: Optional[np.ndarray], bbox: tuple[int, int, int, int],
    entity_id: int, track_id: int, timestamp: float,
) -> str:
    """Save a bounded JPEG sighting crop from ``(x, y, w, h)`` bbox outside locks."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return ""
    try:
        import os
        import cv2
        h, w = frame.shape[:2]
        x, y, bw, bh = [int(v) for v in bbox]
        if bw <= 0 or bh <= 0:
            return ""
        x1, y1 = max(0, min(x, w - 1)), max(0, min(y, h - 1))
        x2, y2 = max(x1, min(x + bw, w)), max(y1, min(y + bh, h))
        if x2 <= x1 or y2 <= y1:
            return ""
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return ""
        crops_dir = getattr(matcher, "crops_dir", None) or os.getenv("TRACKER_CROPS_DIR") or os.path.join("data", "crops")
        os.makedirs(crops_dir, exist_ok=True)
        fname = f"sighting_{entity_id}_{track_id}_{int(timestamp * 1000)}.jpg"
        out_path = os.path.join(crops_dir, fname)
        if cv2.imwrite(out_path, crop):
            return out_path
    except Exception as exc:
        logger.debug("Sighting crop save skipped: %s", exc)
    return ""


def emit_periodic_sighting(
    matcher: Any,
    *,
    entity_id: int,
    name: str,
    category: str,
    track: Track,
    confidence: float,
    source: str,
    zone_id: str,
    timestamp: float,
    video_filename: str = "",
    media_offset_sec: float | None = None,
    frame: Optional[np.ndarray] = None,
) -> bool:
    """Log debounced sightings to TrackerDB and index them into EventFTSIndex when wired."""
    if matcher.db is None:
        return False
    tid = track.track_id
    last_log = matcher._last_sighting_time.get(tid)
    if last_log is not None and (timestamp - last_log < matcher.sighting_interval) and (timestamp >= last_log):
        return False
    resolved_video, resolved_offset = _resolve_media_fields(matcher, video_filename, media_offset_sec, timestamp)
    resolved_run_id = str(getattr(matcher, "run_id", "") or "").strip()
    fallback_cam = "" if (resolved_video and (not source or source == "offline_video" or str(source).startswith("video:"))) else source
    resolved_camera_id = str(getattr(matcher, "camera_id", "") or fallback_cam or "").strip()
    snapshot_path = _save_sighting_crop(matcher, frame, track.bbox, entity_id, tid, timestamp)
    matcher.db.add_sighting(
        entity_id=entity_id, track_id=tid, source=source, timestamp=timestamp, zone_id=zone_id,
        bbox=track.bbox, confidence=confidence, snapshot_path=snapshot_path,
        video_filename=resolved_video, media_offset_sec=resolved_offset, camera_id=resolved_camera_id, run_id=resolved_run_id,
    )
    matcher._last_sighting_time[tid] = timestamp
    _index_periodic_sighting_fts(
        matcher, entity_id=entity_id, name=name, category=category, track_id=tid,
        source=source, zone_id=zone_id, confidence=confidence, timestamp=timestamp,
        video_filename=resolved_video, media_offset_sec=resolved_offset, run_id=resolved_run_id,
    )
    return True


def apply_topology_priors(
    topology: Any,
    gallery_entity_ids: list[int],
    gallery_names: list[str],
    similarities: np.ndarray,
    source: str,
    zone_id: str,
    now: float,
) -> dict[int, Any]:
    """Compute and apply cross-camera transition predictive spatial priors to similarity vector."""
    matched_priors: dict[int, Any] = {}
    for g_idx, g_eid in enumerate(gallery_entity_ids):
        boosted_sim, prior = topology.compute_weighted_similarity(
            visual_similarity=float(similarities[g_idx]),
            candidate_entity_id=g_eid,
            candidate_name=gallery_names[g_idx],
            target_camera=source,
            target_zone=zone_id,
            timestamp=now,
        )
        similarities[g_idx] = boosted_sim
        if prior is not None:
            matched_priors[g_idx] = prior
    return matched_priors


def _apply_identified_metadata(
    matcher: Any, track: Track, entity_id: int, name: str, category: str,
    best_score: float, source: str, now: float, zone_id: str,
    *, avatar_lookup: dict[int, str] | None = None,
) -> None:
    """Propagate confirmed entity identity and avatar URL onto Track and WorldEntityBridge."""
    avatars = avatar_lookup if avatar_lookup is not None else (getattr(matcher, "entity_avatars", None) or {})
    avatar_url = avatars.get(entity_id)
    if avatar_url:
        setattr(track, "avatar_url", avatar_url)
    elif hasattr(track, "avatar_url"):
        delattr(track, "avatar_url")
    if matcher.world_bridge is not None:
        matcher.world_bridge.sync_track_identification(
            source, track, entity_id, name=name, category=category,
            confidence=best_score, zone_id=zone_id, timestamp=now,
        )
        return
    setattr(track, "entity_id", entity_id)
    setattr(track, "entity_name", name)
    setattr(track, "entity_category", category)
    setattr(track, "reid_score", best_score)
    setattr(track, "identity_label", name)


def process_confirmed_identification(
    matcher: Any, track: Track, best_idx: int, best_score: float, query_vec: np.ndarray,
    source: str, now: float, zone_id: str, *, frame: Optional[np.ndarray] = None, snap: Any = None,
) -> Optional[EntityIdentifiedEvent]:
    """Update track metadata, debounce sightings in DB, and execute continuous EMA adaptation."""
    tid, src = track.track_id, (snap if snap is not None else matcher)
    entity_id, name, category = src.gallery_entity_ids[best_idx], src.gallery_names[best_idx], src.gallery_categories[best_idx]
    _apply_identified_metadata(
        matcher, track, entity_id, name, category, best_score, source, now, zone_id,
        avatar_lookup=getattr(src, "entity_avatars", None),
    )
    event = None
    prev_eid = matcher._identified_tracks[tid]["entity_id"] if tid in matcher._identified_tracks else None
    if prev_eid is None or prev_eid != entity_id:
        matcher._feature_buffer.record_identification(
            tid, entity_id, name, category, best_score, avatar_url=getattr(track, "avatar_url", None)
        )
        event = EntityIdentifiedEvent(
            entity_id=entity_id, name=name, category=category, track_id=tid,
            similarity=best_score, source=source, timestamp=now, zone_id=zone_id, bbox=track.bbox,
        )
    if matcher.auto_adaptive_memory and best_score >= matcher.ema_confidence_threshold:
        matcher._apply_bounded_ema_update(entity_id=entity_id, query_vec=query_vec, gallery_idx=best_idx, timestamp=now)
    emit_periodic_sighting(
        matcher, entity_id=entity_id, name=name, category=category,
        track=track, confidence=best_score, source=source, zone_id=zone_id, timestamp=now, frame=frame,
    )
    return event
