"""PipelineBundle container, deterministic teardown, and subsystem builders."""

from dataclasses import dataclass, field
import logging
import threading
from typing import Any

from intelligent_tracker.active_learning import ActiveLearningManager
from intelligent_tracker.analytics import AnalyticsEngine
from intelligent_tracker.database import TrackerDB
from intelligent_tracker.enrollment import UniversalEnrollmentManager
from intelligent_tracker.events import EventBus, setup_event_pipeline
from intelligent_tracker.geometry import Tripwire, ZoneROI
from intelligent_tracker.matcher import GalleryMatcher
from intelligent_tracker.matching._reid_cadence import resolve_reid_cadence_intervals
from intelligent_tracker.memory import ConfidenceEngine, EventFTSIndex
from intelligent_tracker.pipeline._detector_setup import build_detector_with_status
from intelligent_tracker.pipeline._world_setup import register_world_children
from intelligent_tracker.pipeline.config import PipelineConfig
from intelligent_tracker.reid import ReIDExtractorFactory
from intelligent_tracker.rsac import RSACManager
from intelligent_tracker.tracker import TrackerFactory
from intelligent_tracker.video import PipelineVideoWriter, VideoSource
from intelligent_tracker.world import (
    CameraNode,
    OwnershipAssociationEngine,
    WorldEntityBridge,
    WorldGraph,
    WorldRuleEngine,
)

logger = logging.getLogger("intelligent_tracker.pipeline.bundle")


def _safe_call(obj: Any, method: str, *args: Any) -> None:
    """Invoke a cleanup method on an optional subsystem without propagating errors."""
    if obj is None or not hasattr(obj, method):
        return
    try:
        getattr(obj, method)(*args)
    except Exception as exc:
        logger.debug("Cleanup %s.%s() raised: %s", type(obj).__name__, method, exc)


@dataclass
class PipelineBundle:
    """Encapsulates all initialized CV, Re-ID, analytics, and event subsystems."""

    config: PipelineConfig
    db: TrackerDB | None = None
    video_source: VideoSource | None = None
    detector: Any = None
    detector_status: str = "ready"
    detector_error: str | None = None
    tracker: Any = None
    analytics: AnalyticsEngine | None = None
    reid_extractor: Any = None
    gallery_matcher: GalleryMatcher | None = None
    learned_class_matcher: Any = None
    rsac_manager: RSACManager | None = None
    active_learning: ActiveLearningManager | None = None
    enrollment_manager: UniversalEnrollmentManager | None = None
    event_bus: EventBus | None = None
    event_pipeline: dict[str, Any] | None = None
    confidence_engine: ConfidenceEngine | None = None
    event_fts_index: EventFTSIndex | None = None
    world_graph: WorldGraph | None = None
    world_bridge: WorldEntityBridge | None = None
    world_rule_engine: WorldRuleEngine | None = None
    writer: Any = None
    _owns_event_bus: bool = True
    _owns_fts_index: bool = True
    _closed: bool = False
    _close_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def close(self) -> None:
        """Deterministically release all owned resources and background workers."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True

            _safe_call(self.writer, "release")
            _safe_call(self.video_source, "stop")
            _safe_call(self.video_source, "release")
            _safe_call(self.world_rule_engine, "stop")

            if isinstance(self.event_pipeline, dict):
                _safe_call(self.event_pipeline.get("rule_engine"), "stop")
                _safe_call(self.event_pipeline.get("mqtt"), "disconnect")
                for webhook in self.event_pipeline.get("webhooks") or []:
                    _safe_call(webhook, "close")
                bus = self.event_pipeline.get("event_bus")
                if bus is not None and bus is not self.event_bus:
                    _safe_call(bus, "stop")

            if self._owns_fts_index:
                _safe_call(self.event_fts_index, "detach")
            if self._owns_event_bus:
                _safe_call(self.event_bus, "stop")
            _safe_call(self.db, "close")


def build_database(db_path: str | None) -> TrackerDB | None:
    """Initialize TrackerDB when a database path is configured."""
    if not db_path:
        return None
    try:
        return TrackerDB(db_path)
    except Exception as exc:
        logger.error("Database initialization failed (%s): %s", db_path, exc)
        return None


def build_video_source(config: PipelineConfig) -> VideoSource:
    """Construct a VideoSource instance from normalized PipelineConfig."""
    res_w, res_h = config.resolution
    return VideoSource(
        source=config.source,
        buffer_size=config.buffer_size,
        auto_reconnect=config.auto_reconnect,
        reconnect_delay=config.reconnect_delay,
        fps_limit=float(config.framerate),
        width=res_w,
        height=res_h,
        loop_video=config.loop_video,
    )


def build_detector(
    config: PipelineConfig,
    *,
    raise_on_error: bool | None = None,
) -> Any:
    """Instantiate detector backend with optional MockDetector/EmptyDetector fallback."""
    detector, _, _ = build_detector_with_status(config, raise_on_error=raise_on_error)
    return detector


def build_tracker(config: PipelineConfig) -> Any:
    """Instantiate multi-object tracker backend."""
    if config.tracker_type == "sort":
        return TrackerFactory.create(
            "sort", max_age=config.max_disappeared, min_hits=config.min_hits,
            iou_threshold=config.iou_threshold, coast_frames=config.tracker_coast_frames,
            coast_seconds=config.tracker_coast_seconds,
            high_conf_threshold=config.tracker_high_conf_threshold,
            low_conf_threshold=config.tracker_low_conf_threshold,
        )
    return TrackerFactory.create(
        config.tracker_type,
        max_disappeared=config.max_disappeared,
        min_hits=config.min_hits,
        iou_threshold=config.iou_threshold,
        coast_frames=config.tracker_coast_frames,
        coast_seconds=config.tracker_coast_seconds,
    )


def build_analytics(
    config: PipelineConfig,
    video_source: VideoSource | None = None,
) -> AnalyticsEngine:
    """Instantiate AnalyticsEngine and register configured tripwires and zones."""
    res_w, res_h = config.resolution
    active_w = getattr(video_source, "width", res_w)
    active_h = getattr(video_source, "height", res_h)
    analytics = AnalyticsEngine(
        resolution=(active_w, active_h),
        heatmap_enabled=config.heatmap_enabled,
        heatmap_decay=config.heatmap_decay,
        camera_id=config.camera_id,
    )
    for tw in config.tripwires:
        line = tw.get("line")
        if line and len(line) >= 2:
            analytics.add_tripwire(Tripwire(
                line_segment=line,
                name=tw.get("name", "tripwire"),
                bidirectional=bool(tw.get("bidirectional", True)),
                color=tuple(tw.get("color", [0, 255, 255])),
            ))
    for zone in config.zones:
        poly = zone.get("polygon")
        if poly and len(poly) >= 3:
            analytics.add_zone(ZoneROI(
                polygon=poly,
                name=zone.get("name", "zone"),
                dwell_threshold=float(zone.get("dwell_threshold", 5.0)),
                color=tuple(zone.get("color", [0, 200, 100])),
                capacity_limit=zone.get("capacity_limit", zone.get("max_occupancy")),
            ))
    return analytics


def build_reid(
    config: PipelineConfig,
    db: TrackerDB | None,
) -> tuple[Any, GalleryMatcher | None]:
    """Instantiate Re-ID feature extractor and GalleryMatcher."""
    if not config.reid_model or db is None:
        return None, None
    try:
        extractor = ReIDExtractorFactory.create(config.reid_model)
        reid_cfg = config.raw_config.get("reid") or {}
        hyst_k = int(reid_cfg.get("hysteresis_k", 3))
        locked_iv, unmatched_iv = resolve_reid_cadence_intervals(reid_cfg)
        matcher = GalleryMatcher(
            db=db, extractor=extractor, reid_threshold=config.reid_threshold,
            camera_id=config.camera_id, tracked_categories=config.tracked_categories, hysteresis_k=hyst_k,
            reid_locked_interval_s=locked_iv, reid_unmatched_interval_s=unmatched_iv,
        )
        return extractor, matcher
    except Exception as exc:
        logger.warning("Re-ID initialization warning: %s", exc)
        return None, None


def build_events(
    config: PipelineConfig,
    analytics: AnalyticsEngine | None = None,
    event_bus: EventBus | None = None,
) -> tuple[dict[str, Any] | None, EventBus | None]:
    """Initialize event pipeline and EventBus, wiring them to analytics."""
    event_pipeline: dict[str, Any] | None = None
    raw = config.raw_config
    alert_cfg = raw.get("alerting", raw.get("events"))
    if alert_cfg and event_bus is None:
        try:
            event_pipeline = setup_event_pipeline(raw)
            event_bus = event_pipeline.get("event_bus")
        except Exception as exc:
            logger.warning("Event pipeline setup warning: %s", exc)

    if event_bus is None and config.enable_event_bus_fallback:
        event_bus = EventBus(capacity=500)
        event_bus.start()

    if analytics is not None and event_bus is not None:
        analytics.event_bus = event_bus
    return event_pipeline, event_bus


def build_confidence_engine(
    db: TrackerDB | None,
    event_bus: EventBus | None = None,
    confidence_engine: ConfidenceEngine | None = None,
) -> ConfidenceEngine:
    """Instantiate ConfidenceEngine backed by TrackerDB when available."""
    return confidence_engine if confidence_engine is not None else ConfidenceEngine(db=db, event_bus=event_bus)


def build_memory_index(
    config: PipelineConfig,
    db: TrackerDB | None,
    event_bus: EventBus | None,
    event_fts_index: EventFTSIndex | None = None,
) -> EventFTSIndex | None:
    """Attach EventFTSIndex to EventBus when memory indexing is enabled."""
    if event_fts_index is not None:
        return event_fts_index
    if not config.enable_memory_indexing or db is None or event_bus is None:
        return None
    return EventFTSIndex(db=db, event_bus=event_bus, auto_attach=True)


def build_governance(
    config: PipelineConfig,
    db: TrackerDB | None,
    analytics: AnalyticsEngine | None,
    gallery_matcher: GalleryMatcher | None,
    reid_extractor: Any,
    event_bus: EventBus | None,
    confidence_engine: ConfidenceEngine | None = None,
) -> tuple[RSACManager | None, ActiveLearningManager | None, UniversalEnrollmentManager | None]:
    """Initialize RSAC, active learning, and universal enrollment managers."""
    if not config.enable_governance or db is None:
        return None, None, None
    rsac_mgr: RSACManager | None = None
    al_mgr: ActiveLearningManager | None = None
    enr_mgr: UniversalEnrollmentManager | None = None
    try:
        rsac_mgr = RSACManager(db=db)
        if analytics is not None:
            analytics.rsac_manager = rsac_mgr
    except Exception as exc:
        logger.warning("RSACManager initialization warning: %s", exc)
    try:
        al_mgr = ActiveLearningManager(
            db=db, matcher=gallery_matcher, event_bus=event_bus, confidence_engine=confidence_engine,
        )
        if gallery_matcher is not None:
            gallery_matcher.active_learning = al_mgr
        enr_extractor = reid_extractor or (ReIDExtractorFactory.create("mock") if not config.reid_model else None)
        enr_mgr = UniversalEnrollmentManager(db=db, extractor=enr_extractor, matcher=gallery_matcher)
    except Exception as exc:
        logger.warning("ActiveLearning / Enrollment initialization warning: %s", exc)
    return rsac_mgr, al_mgr, enr_mgr


def build_writer(config: PipelineConfig) -> PipelineVideoWriter | None:
    """Initialize optional PipelineVideoWriter when output_path is configured."""
    if not config.output_path:
        return None
    return PipelineVideoWriter(
        config.output_path,
        fps=float(config.framerate),
        resolution=config.resolution,
    )


def build_world(
    config: PipelineConfig,
    *,
    world_graph: WorldGraph | None = None,
    db: TrackerDB | None = None,
    analytics: AnalyticsEngine | None = None,
    gallery_matcher: GalleryMatcher | None = None,
    event_bus: EventBus | None = None,
    confidence_engine: ConfidenceEngine | None = None,
) -> tuple[WorldGraph, WorldEntityBridge, WorldRuleEngine | None]:
    """Initialize scoped WorldGraph, WorldEntityBridge, and optional WorldRuleEngine."""
    graph = world_graph if world_graph is not None else WorldGraph(event_bus=event_bus)
    if getattr(graph, "_event_bus", None) is None and event_bus is not None:
        graph._event_bus = event_bus
    graph.register_camera(CameraNode(
        camera_id=config.camera_id,
        name=config.camera_name or config.camera_id,
        source=str(config.source),
        enabled=True,
    ))
    register_world_children(graph, config, analytics)
    bridge = WorldEntityBridge(
        graph,
        db=db,
        coordinate_mapper=getattr(graph, "coordinate_mapper", None),
        handoff_coordinator=getattr(graph, "handoff_coordinator", None),
        confidence_engine=confidence_engine,
    )
    if gallery_matcher is not None:
        gallery_matcher.camera_id = config.camera_id
        gallery_matcher.world_bridge = bridge
    if getattr(graph, "ownership_engine", None) is None:
        graph.ownership_engine = OwnershipAssociationEngine(graph)
    rule_engine: WorldRuleEngine | None = None
    if event_bus is not None:
        rule_engine = WorldRuleEngine(graph, event_bus)
        rule_engine.start()
    return graph, bridge, rule_engine
