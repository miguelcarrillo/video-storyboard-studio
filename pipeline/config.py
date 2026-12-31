"""Canonical pipeline defaults and the shared ``PipelineConfig`` object.

CLI, TUI and service requests all read these defaults so media parameters do not
drift between entry points. ``PipelineConfig`` is also the single object the
CLI validates and passes down to the video/image/bundle stages.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pipeline.naming import DEFAULT_SLUG_MAX_LENGTH

DEFAULT_SAMPLE_FPS = 1.0
DEFAULT_HASH_THRESHOLD = 5
DEFAULT_MAX_WIDTH = 1280
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_WORKERS = 4
DEFAULT_WHISPER_MODEL = "base"
DEFAULT_DEVICE = "cpu"
DEFAULT_CHUNK_MODE = "auto"
DEFAULT_CHUNK_THRESHOLD_SEC = 900.0
DEFAULT_CHUNK_SEC = 600.0
DEFAULT_CHUNK_OVERLAP_SEC = 20.0
DEFAULT_OUTPUT_LANGUAGE = "en"
DEFAULT_FILENAME_MODE = "content"
DEFAULT_MOC_MIN_NOTES = 5


@dataclass
class PipelineConfig:
    """All options shared by the CLI, TUI and headless service jobs."""

    inputs_dir: Path = Path("videos")
    input_type: str = "auto"
    excluded_dir: Path = Path("excluded")
    work_dir: Path = Path("work")
    output_dir: Path = Path("output")
    prompt_file: Path = Path("prompts/agent_final.md")
    image_prompt_file: Path = Path("prompts/screenshot_final.md")
    bundle_prompt_file: Path = Path("prompts/bundle_final.md")
    batch_mode: str = "per-file"
    output_format: str = "auto"
    filename_mode: str = DEFAULT_FILENAME_MODE
    slug_max_length: int = DEFAULT_SLUG_MAX_LENGTH
    whisper_model: str = DEFAULT_WHISPER_MODEL
    device: str = DEFAULT_DEVICE
    sample_fps: float = DEFAULT_SAMPLE_FPS
    hash_threshold: int = DEFAULT_HASH_THRESHOLD
    max_width: int = DEFAULT_MAX_WIDTH
    chunk_mode: str = DEFAULT_CHUNK_MODE
    chunk_threshold_sec: float = DEFAULT_CHUNK_THRESHOLD_SEC
    chunk_sec: float = DEFAULT_CHUNK_SEC
    overlap_sec: float = DEFAULT_CHUNK_OVERLAP_SEC
    output_language: str = DEFAULT_OUTPUT_LANGUAGE
    model: str | None = None
    attach: str | None = None
    skip_prep: bool = False
    force_rechunk: bool = False
    max_retries: int = DEFAULT_MAX_RETRIES
    max_workers: int = DEFAULT_MAX_WORKERS
    events_jsonl: bool = False
    quiet: bool = False

    def validate(self) -> None:
        """Raise ValueError with the first invalid option, if any."""
        if self.sample_fps <= 0:
            raise ValueError("--sample-fps must be greater than 0")
        if self.max_width <= 0:
            raise ValueError("--max-width must be greater than 0")
        if self.hash_threshold < 0:
            raise ValueError("--hash-threshold must be >= 0")
        if self.slug_max_length <= 0:
            raise ValueError("--slug-max-length must be greater than 0")
        if self.max_retries < 0:
            raise ValueError("--max-retries must be >= 0")
        if self.max_workers < 1:
            raise ValueError("--max-workers must be >= 1")
        if self.chunk_threshold_sec <= 0:
            raise ValueError("--chunk-threshold-seconds must be greater than 0")
        if self.chunk_sec <= 0:
            raise ValueError("--chunk-seconds must be greater than 0")
        if self.overlap_sec < 0:
            raise ValueError("--chunk-overlap-seconds must be >= 0")
        if self.chunk_sec <= self.overlap_sec:
            raise ValueError("--chunk-seconds must be greater than --chunk-overlap-seconds")


__all__ = [
    "DEFAULT_CHUNK_MODE",
    "DEFAULT_CHUNK_OVERLAP_SEC",
    "DEFAULT_CHUNK_SEC",
    "DEFAULT_CHUNK_THRESHOLD_SEC",
    "DEFAULT_DEVICE",
    "DEFAULT_FILENAME_MODE",
    "DEFAULT_HASH_THRESHOLD",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_WIDTH",
    "DEFAULT_MAX_WORKERS",
    "DEFAULT_MOC_MIN_NOTES",
    "DEFAULT_OUTPUT_LANGUAGE",
    "DEFAULT_SAMPLE_FPS",
    "DEFAULT_SLUG_MAX_LENGTH",
    "DEFAULT_WHISPER_MODEL",
    "PipelineConfig",
]
