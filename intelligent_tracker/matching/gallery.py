"""Gallery Matcher & Re-Appearance Engine.

Coordinates short-term frame-to-frame multi-object tracking with long-term visual Re-ID
gallery matching against TrackerDB and in-memory session tracking.
"""

import threading
import time
import logging
from typing import Dict, List, Optional, Any
import numpy as np

from intelligent_tracker.database import TrackerDB
from intelligent_tracker.reid import BaseFeatureExtractor
from intelligent_tracker.tracker import Track, check_track_occlusions
from intelligent_tracker.matching.types import EntityIdentifiedEvent
from intelligent_tracker.matching.feature_buffer import TrackFeatureBuffer
from intelligent_tracker.matching.identity_hysteresis import IdentityHysteresisTracker
from intelligent_tracker.matching.session_gallery import SessionGalleryManager
from intelligent_tracker.matching.adaptive_memory import apply_bounded_ema_update
from intelligent_tracker.matching._gallery_matching import (
    enforce_unique_entity_bindings,
    log_skipped_signature_dims,
    match_persistent_gallery,
)
from intelligent_tracker.matching._gallery_snapshot import (
    GallerySnapshot,
    apply_snapshot_to_matcher,
    build_gallery_snapshot,
    empty_gallery_snapshot,
    extract_track_features_batch,
)
from intelligent_tracker.matching._reid_cadence import ReidCadencePolicy, should_skip_by_cadence

logger = logging.getLogger(__name__)
_COASTING_STATES = frozenset({"coasting", "occluded", "predicting"})


def _is_coasting_or_occluded(track: Track) -> bool:
    """Return True when a track is coasting/occluded and must not pollute Re-ID features."""
    return getattr(track, "missed_frames", 0) > 0 or getattr(track, "state", "") in _COASTING_STATES


def _should_skip_track_reid(matcher: "GalleryMatcher", track: Track, now: float) -> bool:
    """Return True when a track should bypass feature extraction while preserving locked identity."""
    if getattr(track, "is_cluttered", False):
        return True
    locked = matcher.hysteresis.get_locked(track.track_id)
    if _is_coasting_or_occluded(track):
        matcher._feature_buffer.mark_active(track.track_id, now)
        if locked is not None:
            matcher.hysteresis.apply_to_track(track, locked)
        else:
            matcher._feature_buffer.restore_track_identity(track)
        return True
    unready = (
        (track.hits < matcher.min_track_hits and getattr(track, "state", "") != "confirmed")
        or track.bbox[2] <= 4 or track.bbox[3] <= 4 or matcher.extractor is None
    )
    if unready:
        if locked is not None:
            matcher.hysteresis.apply_to_track(track, locked)
        return True
    return should_skip_by_cadence(matcher, track, locked, now)


def _snapshot_of(matcher: "GalleryMatcher") -> GallerySnapshot:
    """Return the current immutable gallery snapshot atomically under lock."""
    with matcher._gallery_lock:
        return matcher._snapshot


class GalleryMatcher:
    """Coordinates gallery Re-ID matching between active tracks and persistent TrackerDB."""

    def __init__(
        self,
        db: Optional[TrackerDB] = None, extractor: Optional[BaseFeatureExtractor] = None,
        reid_threshold: float = 0.65, feature_history_len: int = 10, sighting_interval: float = 4.0,
        min_track_hits: int = 2, auto_session_gallery: bool = True, session_reid_threshold: float = 0.55,
        spatial_bonus_radius: float = 200.0, spatial_bonus_max_dt: float = 60.0,
        topology: Optional[Any] = None, camera_id: str = "cam_01", active_learning: Optional[Any] = None,
        auto_adaptive_memory: bool = True, ema_alpha: float = 0.05, ema_confidence_threshold: float = 0.75,
        min_anchor_similarity: float = 0.65, max_drift_threshold: Optional[float] = None,
        world_bridge: Optional[Any] = None, **kwargs: Any,
    ):
        self.db, self.extractor, self.topology = db, extractor, topology
        self.camera_id, self.active_learning, self.world_bridge = camera_id, active_learning, world_bridge
        self.fts_index = kwargs.get("fts_index")
        self.auto_adaptive_memory = bool(auto_adaptive_memory)
        self.ema_alpha, self.ema_confidence_threshold = float(ema_alpha), float(ema_confidence_threshold)
        self.min_anchor_similarity = float(max_drift_threshold if max_drift_threshold is not None else min_anchor_similarity)
        self.reid_threshold, self.feature_history_len = float(reid_threshold), int(feature_history_len)
        self.sighting_interval, self.min_track_hits = float(sighting_interval), int(min_track_hits)
        self.auto_session_gallery = bool(auto_session_gallery)
        self.session_reid_threshold = float(session_reid_threshold)
        self.spatial_bonus_radius, self.spatial_bonus_max_dt = float(spatial_bonus_radius), float(spatial_bonus_max_dt)
        self.negative_suppression_threshold = float(kwargs.get("negative_suppression_threshold", 0.78))
        self.global_negative_threshold = float(kwargs.get("global_negative_threshold", 0.82))
        raw_cats = kwargs.get("tracked_categories")
        self.tracked_categories: Optional[List[str]] = (
            [str(c).strip().lower() for c in raw_cats if str(c).strip()] or None
            if raw_cats is not None
            else None
        )
        self._init_runtime_caches(kwargs)
        self.reload_gallery()

    def _init_runtime_caches(self, kwargs: Dict[str, Any]) -> None:
        """Initialize session gallery, feature buffer, hysteresis tracker, and gallery arrays."""
        coast_grace = float(kwargs.get("coast_grace_seconds", 2.0))
        self._session_manager = SessionGalleryManager(
            session_reid_threshold=self.session_reid_threshold,
            spatial_bonus_radius=self.spatial_bonus_radius,
            spatial_bonus_max_dt=self.spatial_bonus_max_dt,
            feature_history_len=self.feature_history_len,
        )
        self.session_entities = self._session_manager.session_entities
        self._active_tracks_cache: Dict[int, Track] = {}
        self._feature_buffer = TrackFeatureBuffer(
            feature_history_len=self.feature_history_len, coast_grace_seconds=coast_grace,
        )
        self.hysteresis = IdentityHysteresisTracker(
            confirm_k=int(kwargs.get("hysteresis_k", kwargs.get("confirm_k", 1))),
            confirm_threshold=float(kwargs.get("hysteresis_threshold", kwargs.get("confirm_threshold", self.reid_threshold))),
            contradict_m=int(kwargs.get("hysteresis_contradict_m", kwargs.get("contradict_m", 5))),
            coast_grace_seconds=coast_grace,
        )
        self._track_features = self._feature_buffer.track_features
        self._last_sighting_time = self._feature_buffer.last_sighting_time
        self._identified_tracks = self._feature_buffer.identified_tracks
        self._cadence = ReidCadencePolicy(
            locked_interval_s=float(kwargs.get("reid_locked_interval_s", 0.0)),
            unmatched_interval_s=float(kwargs.get("reid_unmatched_interval_s", 0.0)),
        )
        self._gallery_lock = threading.Lock()
        self._snapshot = empty_gallery_snapshot()
        apply_snapshot_to_matcher(self, self._snapshot)

    @property
    def next_session_id(self) -> int:
        return self._session_manager.next_session_id

    def reload_gallery(self):
        """Reload and atomically swap enrolled active signatures from SQLite database."""
        self._cadence.reset()
        snap, sigs = build_gallery_snapshot(self.db, self.extractor)
        apply_snapshot_to_matcher(self, snap)
        expected_dim = getattr(self.extractor, "embedding_dim", None)
        if self.db is not None and not snap.gallery_entity_ids and sigs:
            log_skipped_signature_dims(self, expected_dim, snap.gallery_entity_ids, sigs=sigs)

    refresh_gallery = reload_gallery

    @property
    def gallery_size(self) -> int:
        return len(_snapshot_of(self).gallery_entity_ids)

    def _get_smoothed_embedding(self, track_id: int) -> Optional[np.ndarray]:
        """Compute mean feature vector from accumulated history."""
        return self._feature_buffer.get_smoothed_embedding(track_id)

    def _match_persistent_gallery(
        self, track: Track, query_vec: np.ndarray, frame: np.ndarray,
        source: str, now: float, zone_id: str,
    ) -> Optional[EntityIdentifiedEvent]:
        """Query persistent database gallery with class compatibility, priors, and active learning."""
        return match_persistent_gallery(self, track, query_vec, frame, source, now, zone_id)

    def match_track(
        self,
        track: Track,
        frame: np.ndarray,
        source: str = "",
        timestamp: Optional[float] = None,
        zone_id: str = "",
        *,
        precomputed_feat: Optional[np.ndarray] = None,
        skip_checked: bool = False,
    ) -> Optional[EntityIdentifiedEvent]:
        """Process a single track: extract feature, smooth embedding, and query gallery."""
        now = timestamp if timestamp is not None else time.time()
        if (not skip_checked and _should_skip_track_reid(self, track, now)) or self.extractor is None:
            return None

        source = source or self.camera_id
        zone_id = zone_id or getattr(track, "current_zone", "") or ""
        feat = precomputed_feat if precomputed_feat is not None else self.extractor.extract(frame, track.bbox)
        self._feature_buffer.append(track.track_id, feat, now)
        query_vec = self._get_smoothed_embedding(track.track_id)
        if query_vec is None:
            return None
        track.last_embedding = query_vec

        if self.gallery_size > 0:
            ev = self._match_persistent_gallery(track, query_vec, frame, source, now, zone_id)
            if ev is not None or getattr(track, "entity_id", None) is not None:
                self._cadence.record_extraction(track.track_id, track.bbox, now, is_locked=(self.hysteresis.get_locked(track.track_id) is not None))
                return ev
        if self.auto_session_gallery and getattr(track, "entity_name", None) is None:
            self._match_session_track(track, feat, query_vec, source, zone_id, now)
        self._cadence.record_extraction(track.track_id, track.bbox, now, is_locked=(self.hysteresis.get_locked(track.track_id) is not None))
        return None

    def _match_session_track(
        self, track: Track, feat: np.ndarray, query_vec: np.ndarray,
        source: str, zone_id: str, now: float,
    ) -> None:
        """Assign or update ephemeral session entity for an unidentified track."""
        if not self._session_manager.update_existing_track_session(track, feat, now):
            matched = self._session_manager.match_returning_entity(
                track, feat, query_vec, now, self._active_tracks_cache
            )
            if not matched:
                self._session_manager.allocate_new_session_entity(
                    track, feat, now, active_tracks_cache=self._active_tracks_cache,
                )
        if self.world_bridge is not None and getattr(track, "session_id", None) is not None:
            self.world_bridge.sync_session_track(
                source, track, track.session_id,
                label=track.identity_label or "", category=track.label,
                zone_id=zone_id, timestamp=now,
            )

    def match_tracks(
        self,
        tracks: Dict[int, Track],
        frame: np.ndarray,
        source: str = "",
        timestamp: Optional[float] = None,
        zone_lookup: Optional[Dict[int, str]] = None,
    ) -> List[EntityIdentifiedEvent]:
        """Process all active tracks, update gallery Re-ID status, and return identification events."""
        now = timestamp if timestamp is not None else time.time()
        source = source or self.camera_id
        events = []
        self._active_tracks_cache = tracks

        active_tids = set(tracks.keys())
        self._feature_buffer.prune_stale(active_tids, now)
        self.hysteresis.prune_stale(active_tids, now)
        self._cadence.prune_stale(active_tids)
        self._session_manager.update_exit_telemetry(tracks)
        check_track_occlusions(tracks, timestamp=now)

        ready = [trk for trk in tracks.values() if not _should_skip_track_reid(self, trk, now)]
        batch_feats = extract_track_features_batch(self.extractor, frame, ready)
        for trk in ready:
            tid = trk.track_id
            zid = zone_lookup.get(tid, "") if zone_lookup else ""
            ev = self.match_track(
                trk, frame, source=source, timestamp=now, zone_id=zid,
                precomputed_feat=batch_feats.get(int(tid)), skip_checked=True,
            )
            if ev is not None:
                events.append(ev)

        events = enforce_unique_entity_bindings(self, tracks, events, source)

        if self.world_bridge is not None:
            coasting_tids = {tid for tid, trk in tracks.items() if _is_coasting_or_occluded(trk)}
            self.world_bridge.prune_stale_tracks(
                camera_id=source, active_track_ids=active_tids,
                coasting_track_ids=coasting_tids, timestamp=now,
            )
            self.world_bridge.sync_camera_tracks(source, tracks, zone_lookup=zone_lookup, timestamp=now)

        return events

    def _apply_bounded_ema_update(
        self, entity_id: int, query_vec: Optional[np.ndarray] = None,
        gallery_idx: Optional[int] = None, timestamp: Optional[float] = None,
        candidate_features: Optional[np.ndarray] = None, track_confidence: float = 0.9,
    ) -> bool:
        """Continuously adapt running descriptor centroid using Bounded Exponential Moving Average."""
        snap = _snapshot_of(self)
        return apply_bounded_ema_update(
            db=self.db, gallery_matrix=snap.gallery_matrix, gallery_entity_ids=snap.gallery_entity_ids,
            ema_alpha=self.ema_alpha, min_anchor_similarity=self.min_anchor_similarity,
            entity_id=entity_id, query_vec=query_vec, gallery_idx=gallery_idx,
            timestamp=timestamp, candidate_features=candidate_features, track_confidence=track_confidence,
        )

    def reassign_track(
        self,
        track: Track,
        new_entity_id: int,
        frame: Optional[np.ndarray] = None,
    ) -> bool:
        """Manually reassign a track to a different entity and optionally enroll a crop."""
        entity = self.db.get_entity(new_entity_id) if self.db is not None else None
        if not entity:
            return False

        if frame is not None and self.extractor is not None and self.db is not None:
            feat = self.extractor.extract(frame, track.bbox)
            self.db.add_signature(new_entity_id, feat)
            self.reload_gallery()

        avatar_url = self.entity_avatars.get(new_entity_id)
        self.hysteresis.force_bind(
            track.track_id, new_entity_id, entity["name"], entity["category"],
            avatar_url=avatar_url, track=track,
        )
        if self.world_bridge is not None:
            self.world_bridge.reassign_track(
                self.camera_id, track, new_entity_id,
                name=entity["name"], category=entity["category"],
            )
        self._identified_tracks[track.track_id] = {
            "entity_id": new_entity_id, "name": entity["name"],
            "category": entity["category"], "similarity": 1.0, "avatar_url": avatar_url,
        }
        return True
