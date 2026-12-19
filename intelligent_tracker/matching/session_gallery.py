"""Automatic in-memory session gallery tracking and dead-reckoning re-linking."""

from collections import deque
import logging
from typing import Dict, Tuple, Any, Optional
import numpy as np

from intelligent_tracker.matching.types import SessionEntity
from intelligent_tracker.tracker.association import classes_compatible

logger = logging.getLogger(__name__)


class SessionGalleryManager:
    """Manages automatic session identities, dropout re-linking, and exit telemetry."""

    def __init__(
        self,
        session_reid_threshold: float = 0.55,
        spatial_bonus_radius: float = 200.0,
        spatial_bonus_max_dt: float = 60.0,
        feature_history_len: int = 10,
        max_entities: int = 200,
    ):
        self.session_reid_threshold = float(session_reid_threshold)
        self.spatial_bonus_radius = float(spatial_bonus_radius)
        self.spatial_bonus_max_dt = float(spatial_bonus_max_dt)
        self.feature_history_len = int(feature_history_len)
        self.max_entities = max(1, int(max_entities))

        self.session_entities: Dict[int, SessionEntity] = {}
        self.next_session_id: int = 1
        self._centroid_cache: Dict[int, Tuple[int, np.ndarray]] = {}
        self.shape_mismatch_count: int = 0

    def update_existing_track_session(self, track: Any, feat: np.ndarray, now: float) -> bool:
        """Update feature history and telemetry if track is already bound to a session entity."""
        if track.session_id is not None and track.session_id in self.session_entities:
            ent = self.session_entities[track.session_id]
            ent.feature_history.append(feat)
            self._centroid_cache.pop(ent.session_id, None)
            ent.last_seen = now
            ent.last_centroid = track.centroid
            ent.exit_point = None
            ent.exit_time = None
            track.identity_label = ent.label
            return True
        return False

    def compute_spatial_bonus(
        self,
        ent: SessionEntity,
        track_centroid: Tuple[float, float],
        now: float,
    ) -> float:
        """Compute proximity bonus for entity re-appearance near last seen exit point."""
        ref_point = ent.exit_point if ent.exit_point is not None else ent.last_centroid
        ref_time = ent.exit_time if ent.exit_time is not None else ent.last_seen
        dt = max(0.0, now - ref_time)
        if dt <= self.spatial_bonus_max_dt and ref_point is not None:
            dx = track_centroid[0] - ref_point[0]
            dy = track_centroid[1] - ref_point[1]
            dist = float(np.hypot(dx, dy))
            if dist <= self.spatial_bonus_radius:
                return 0.15 * (1.0 - dist / self.spatial_bonus_radius)
        return 0.0

    def _get_cached_embedding(self, ent: SessionEntity) -> Optional[np.ndarray]:
        """Return cached normalized centroid embedding for ``ent``, recomputing only on history change."""
        hist_len = len(ent.feature_history)
        cached = self._centroid_cache.get(ent.session_id)
        if cached is not None and cached[0] == hist_len:
            return cached[1]
        vec = ent.get_embedding()
        if vec is None:
            self._centroid_cache.pop(ent.session_id, None)
            return None
        norm = float(np.linalg.norm(vec))
        normed = (vec / norm) if norm > 1e-7 else vec
        self._centroid_cache[ent.session_id] = (hist_len, normed)
        return normed

    def _find_best_dormant_candidate(
        self,
        track: Any,
        query_vec: np.ndarray,
        now: float,
        active_tracks_cache: Dict[int, Any],
    ) -> Tuple[Optional[SessionEntity], float]:
        """Search all dormant session entities for the closest visual & spatial match."""
        tid = track.track_id
        best_ent: Optional[SessionEntity] = None
        best_fused_score = -1.0
        active_sids = {
            other_trk.session_id
            for other_tid, other_trk in active_tracks_cache.items()
            if other_tid != tid and getattr(other_trk, "session_id", None) is not None and other_trk.missed_frames == 0
        }
        q_dim = query_vec.shape[0] if hasattr(query_vec, "shape") else 0

        for ent in self.session_entities.values():
            if ent.session_id in active_sids:
                continue
            if not classes_compatible(
                ent.category, 0, getattr(track, "label", "object"), getattr(track, "class_id", 0)
            ):
                continue

            ent_vec = self._get_cached_embedding(ent)
            if ent_vec is None:
                continue
            if ent_vec.shape[0] != q_dim:
                self.shape_mismatch_count += 1
                logger.warning("Session gallery shape mismatch id=%s: %d vs %d", ent.session_id, ent_vec.shape[0], q_dim)
                continue

            visual_sim = float(np.dot(ent_vec, query_vec))
            spatial_bonus = self.compute_spatial_bonus(ent, track.centroid, now)
            fused_score = visual_sim + spatial_bonus

            if fused_score > best_fused_score:
                best_fused_score = fused_score
                best_ent = ent

        return best_ent, best_fused_score

    def match_returning_entity(
        self,
        track: Any,
        feat: np.ndarray,
        query_vec: np.ndarray,
        now: float,
        active_tracks_cache: Dict[int, Any],
    ) -> bool:
        """Attempt to re-link an unassigned track to a dormant session entity via fused affinity."""
        best_ent, best_score = self._find_best_dormant_candidate(
            track, query_vec, now, active_tracks_cache
        )
        if best_ent is not None and best_score >= self.session_reid_threshold:
            track.session_id = best_ent.session_id
            track.identity_label = best_ent.label
            best_ent.assigned_track_ids.append(track.track_id)
            best_ent.feature_history.append(feat)
            self._centroid_cache.pop(best_ent.session_id, None)
            best_ent.last_seen = now
            best_ent.last_centroid = track.centroid
            best_ent.exit_point = None
            best_ent.exit_time = None
            return True

        return False

    def allocate_new_session_entity(
        self, track: Any, feat: np.ndarray, now: float,
        active_tracks_cache: Optional[Dict[int, Any]] = None,
    ) -> SessionEntity:
        """Create and register a new canonical session entity for an unlinked track."""
        sess_id = self.next_session_id
        self.next_session_id += 1
        cat_name = (track.label or "object").capitalize()
        label = f"{cat_name} #{sess_id}"

        new_ent = SessionEntity(
            session_id=sess_id,
            label=label,
            category=track.label or "object",
            feature_history=deque([feat], maxlen=self.feature_history_len),
            first_seen=now,
            last_seen=now,
            last_centroid=track.centroid,
            assigned_track_ids=[track.track_id],
        )
        if len(self.session_entities) >= self.max_entities:
            active_sids = {
                t.session_id for t in (active_tracks_cache or {}).values()
                if getattr(t, "session_id", None) is not None and getattr(t, "missed_frames", 0) == 0
            }
            dormant = [e for e in self.session_entities.values() if e.exit_time is not None and e.session_id not in active_sids]
            inactive = [e for e in self.session_entities.values() if e.session_id not in active_sids]
            pool = dormant or inactive or list(self.session_entities.values())
            victim = min(pool, key=lambda e: (e.exit_time if e.exit_time is not None else e.last_seen))
            self.session_entities.pop(victim.session_id, None)
            self._centroid_cache.pop(victim.session_id, None)
            for t in (active_tracks_cache or {}).values():
                if getattr(t, "session_id", None) == victim.session_id:
                    t.session_id = None
        self.session_entities[sess_id] = new_ent
        track.session_id = sess_id
        track.identity_label = label
        return new_ent

    def update_exit_telemetry(self, tracks: Dict[int, Any]):
        """Update exit point and exit timestamp for session entities whose tracks have disappeared."""
        for ent in self.session_entities.values():
            if ent.exit_point is None:
                active_for_ent = [t for t in ent.assigned_track_ids if t in tracks and tracks[t].missed_frames == 0]
                if not active_for_ent:
                    ent.exit_point = ent.last_centroid
                    ent.exit_time = ent.last_seen
