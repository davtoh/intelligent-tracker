"""Pydantic request schemas for Journey search, video export, and transcript export."""

from pydantic import BaseModel, Field


class JourneyExportV2Request(BaseModel):
    """Request payload for padded journey MP4 + subtitle sidecar export."""

    entity_id: int | None = None
    entity_name: str | None = None
    track_id: int | None = None
    start_time: str | None = None
    end_time: str | None = None
    camera_id: str | None = None
    zone_id: str | None = None
    zones_events_only: bool = False
    pad_sec: float = Field(default=2.0, ge=0.0, le=30.0)
