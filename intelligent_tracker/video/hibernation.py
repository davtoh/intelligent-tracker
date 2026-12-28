"""Deep capture stream hibernation controls for CPU conservation."""

import logging
import threading

logger = logging.getLogger(__name__)


class StreamHibernationMixin:
    """Capture worker hibernation pause/resume control mixin."""

    source: str
    _lock: threading.Lock
    _is_paused: bool
    _pause_event: threading.Event

    def pause(self) -> None:
        """Pause capture worker thread during stream hibernation to conserve CPU."""
        with self._lock:
            self._is_paused = True
            self._measured_fps = 0.0
            samples = getattr(self, "_frame_interval_samples", None)
            if isinstance(samples, list):
                samples.clear()
            self._last_frame_time = None
            self._pause_event.clear()
            from intelligent_tracker.video.uri_redaction import redact_source_uri

            logger.debug("VideoSource '%s': Paused (hibernating).", redact_source_uri(self.source))

    def resume(self) -> None:
        """Resume capture worker thread immediately from hibernation."""
        with self._lock:
            self._is_paused = False
            self._last_frame_time = None
            self._pause_event.set()
            from intelligent_tracker.video.uri_redaction import redact_source_uri

            logger.debug("VideoSource '%s': Resumed from hibernation.", redact_source_uri(self.source))

    @property
    def is_paused(self) -> bool:
        """Returns True if the video capture is currently hibernated."""
        return self._is_paused


__all__ = ["StreamHibernationMixin"]

