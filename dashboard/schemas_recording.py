"""Pydantic schemas for live camera MP4 recording endpoints."""

from typing import Optional

from pydantic import BaseModel, Field


class CameraRecordStartRequest(BaseModel):
    filename: Optional[str] = Field(default=None, description="Optional target MP4 filename in data/videos/")
    fps: Optional[float] = Field(default=None, description="Optional target recording framerate")
    annotated: bool = Field(default=True, description="Record HUD-annotated frames (True) or raw frames (False)")
    record_layers: bool = Field(
        default=True,
        description="Buffer & persist interactive canvas-layer metadata and Occurrence Indexing Report",
    )
    max_frames: Optional[int] = Field(default=None, description="Optional maximum frame count bound")
    max_duration_s: Optional[float] = Field(default=None, description="Optional maximum recording duration in seconds")


class CameraRecordStatusResponse(BaseModel):
    camera_id: str
    is_recording: bool
    status: str
    recording_id: Optional[str] = None
    filename: Optional[str] = None
    output_path: Optional[str] = None
    codec: Optional[str] = None
    fps: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    frames_written: int = 0
    elapsed_s: float = 0.0
    size_bytes: int = 0
    annotated: bool = True
    record_layers: bool = True
    started_at: Optional[float] = None
    stopped_at: Optional[float] = None
    report_run_id: Optional[str] = None
    processing_mode: Optional[str] = None
    deferred_job_id: Optional[str] = None
    transcode_job_id: Optional[str] = None
