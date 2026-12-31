"""Backwards-compatible CLI shim for Video Storyboard Studio.

The video core lives in ``pipeline/video.py`` and the CLI orchestration in
``pipeline/cli.py``; this module keeps ``python build_storyboard.py`` and the
historic ``import build_storyboard`` entry points working.
"""

from __future__ import annotations

import hashlib  # re-exported for legacy callers/tests

from pipeline.cli import build_parser, config_from_args, main
from pipeline.video import (
    ALLOWED_CATEGORIES,
    BRAND_FONT_PATH,
    CHUNK_CACHE_VERSION,
    MAX_OVERALL_SUMMARY_CHARS,
    PIPELINE_VERSION,
    UI_TEXT,
    VIDEO_EXTS,
    PipelineCancelled,
    _brand_font_face_css,
    _norm_title_tokens,
    _truncate_summary,
    build_agent_prompt,
    build_time_windows,
    chunk_fingerprint,
    estimate_duration,
    extract_audio,
    extract_candidate_frames,
    extract_json_object,
    format_mmss,
    invoke_opencode,
    merge_chunk_results,
    normalize_category,
    parse_finite_float,
    process_video,
    render_storyboard_html,
    render_trajectory_md,
    run_chunked,
    run_cmd,
    run_single_shot,
    slice_for_window,
    transcribe_audio,
    validate_and_split,
)

__all__ = [
    "ALLOWED_CATEGORIES",
    "BRAND_FONT_PATH",
    "CHUNK_CACHE_VERSION",
    "MAX_OVERALL_SUMMARY_CHARS",
    "PIPELINE_VERSION",
    "PipelineCancelled",
    "UI_TEXT",
    "VIDEO_EXTS",
    "_brand_font_face_css",
    "_norm_title_tokens",
    "_truncate_summary",
    "build_agent_prompt",
    "build_parser",
    "build_time_windows",
    "chunk_fingerprint",
    "config_from_args",
    "estimate_duration",
    "extract_audio",
    "extract_candidate_frames",
    "extract_json_object",
    "format_mmss",
    "invoke_opencode",
    "main",
    "merge_chunk_results",
    "normalize_category",
    "parse_finite_float",
    "process_video",
    "render_storyboard_html",
    "render_trajectory_md",
    "run_chunked",
    "run_cmd",
    "run_single_shot",
    "slice_for_window",
    "transcribe_audio",
    "validate_and_split",
]

if __name__ == "__main__":
    main()
