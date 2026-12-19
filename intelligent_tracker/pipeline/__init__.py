"""Unified CV pipeline configuration, assembly, and lifecycle management."""

from intelligent_tracker.pipeline.bundle import PipelineBundle, build_writer
from intelligent_tracker.pipeline.config import (
    PipelineConfig,
    load_pipeline_config,
    parse_classes,
    parse_resolution,
)
from intelligent_tracker.pipeline.engine import PipelineEngine
from intelligent_tracker.pipeline.frame_processor import FrameProcessor, FrameStepResult
from intelligent_tracker.pipeline.stage_profiler import StageProfiler

__all__ = [
    "FrameProcessor",
    "FrameStepResult",
    "PipelineBundle",
    "PipelineConfig",
    "PipelineEngine",
    "StageProfiler",
    "build_writer",
    "load_pipeline_config",
    "parse_classes",
    "parse_resolution",
]

