"""Recording Wall-Clock Epoch Resolution Helpers (OBS-127).

Resolves the true recording start Unix epoch (frame 0) from ``live_capture``
``video_runs`` provenance or canonical ``<cam>_YYYYMMDD_HHMMSS_<hex6>``
recording filenames without touching filesystem mtimes.
"""

from datetime import datetime
import os
import re
from typing import Any

_FILENAME_TS_RE = re.compile(r"_(\d{8})_(\d{6})(?:_|\.|$)")


def parse_recording_filename_epoch(filename: str | None) -> float | None:
    """Parse local recording start epoch from ``<cam>_YYYYMMDD_HHMMSS_<hex>.mp4``.

    Matches the local-time naming convention used by
    ``sanitize_recording_filename()`` (including ``_h264`` variants) and
    returns ``None`` when no valid calendar timestamp is embedded.
    """
    base = os.path.basename(str(filename or "").strip())
    if not base:
        return None
    match = _FILENAME_TS_RE.search(base)
    if not match:
        return None
    try:
        dt = datetime.strptime(f"{match.group(1)}{match.group(2)}", "%Y%m%d%H%M%S")
        return float(dt.timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def resolve_recording_epoch(
    video_path: str,
    db: Any | None = None,
) -> tuple[float | None, str]:
    """Resolve ``(started_at_epoch, epoch_source)`` for batch video indexing.

    Resolution priority:
    1. Newest ``live_capture`` row in ``video_runs`` with non-null ``started_at``.
    2. Timestamp parsed from the recording filename (``YYYYMMDD_HHMMSS``).
    3. ``(None, "processing")`` when recording start time is unknown.
    """
    basename = os.path.basename(str(video_path or "").strip())
    if db is not None and basename and hasattr(db, "list_video_runs"):
        try:
            runs = db.list_video_runs(basename) or []
            for run in runs:
                if run.get("run_type") == "live_capture" and run.get("started_at") is not None:
                    return float(run["started_at"]), "live_capture"
        except Exception:
            # Fall back to filename parsing if the database lookup fails.
            pass
    parsed = parse_recording_filename_epoch(basename)
    if parsed is not None:
        return parsed, "filename"
    return None, "processing"
