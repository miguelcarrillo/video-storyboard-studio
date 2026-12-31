"""Unified CLI for Video Storyboard Studio (``build_storyboard.py`` shim).

Parses arguments into one ``PipelineConfig`` and dispatches video, image and
bundle inputs to the pipeline modules.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from pipeline.bundle import run_bundle_job
from pipeline.config import (
    DEFAULT_CHUNK_OVERLAP_SEC,
    DEFAULT_CHUNK_SEC,
    DEFAULT_CHUNK_THRESHOLD_SEC,
    DEFAULT_HASH_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_WIDTH,
    DEFAULT_OUTPUT_LANGUAGE,
    DEFAULT_SAMPLE_FPS,
    DEFAULT_SLUG_MAX_LENGTH,
    PipelineConfig,
)
from pipeline.events import Reporter
from pipeline.images import list_images, run_image_inputs
from pipeline.naming import FILENAME_MODES
from pipeline.schema import SUPPORTED_LANGUAGES
from pipeline.video import VIDEO_EXTS, process_video


def build_parser() -> argparse.ArgumentParser:
    defaults = PipelineConfig()
    parser = argparse.ArgumentParser(
        description="Turn technical videos and screenshots into visual storyboards and clean knowledge notes (Python + OpenCode CLI)."
    )
    parser.add_argument("--inputs-dir", "--videos-dir", dest="inputs_dir", type=Path, default=defaults.inputs_dir, help="Folder containing input videos and/or images.")
    parser.add_argument("--input-type", default=defaults.input_type, choices=["auto", "video", "image"], help="Input kind to process (auto-detect from extensions by default).")
    parser.add_argument("--excluded-dir", type=Path, default=defaults.excluded_dir)
    parser.add_argument("--work-dir", type=Path, default=defaults.work_dir)
    parser.add_argument("--output-dir", type=Path, default=defaults.output_dir)
    parser.add_argument("--prompt-file", type=Path, default=defaults.prompt_file, help="Prompt file for video storyboard extraction.")
    parser.add_argument("--image-prompt-file", type=Path, default=defaults.image_prompt_file, help="Prompt file for screenshot/image note extraction (pass 1 of bundles too).")
    parser.add_argument("--bundle-prompt-file", type=Path, default=defaults.bundle_prompt_file, help="Prompt file for bundle pass-2 coherence/merge synthesis.")
    parser.add_argument("--batch-mode", default=defaults.batch_mode, choices=["per-file", "bundle"], help="per-file: process every image individually (recursive). bundle: each immediate subfolder is one image bundle; loose top-level images/videos stay individual.")
    parser.add_argument("--output-format", default=defaults.output_format, choices=["auto", "md"], help="Output format: auto (video -> HTML, image/bundle -> Markdown) or md (image/bundle only in M2).")
    parser.add_argument("--filename-mode", default=defaults.filename_mode, choices=list(FILENAME_MODES), help="Output filenames for image notes/bundles: content (title-based slug) or source (original stem). Video HTML always uses the video stem.")
    parser.add_argument("--slug-max-length", type=int, default=defaults.slug_max_length, help="Maximum length for content-based output filename slugs.")
    parser.add_argument("--whisper-model", default=defaults.whisper_model)
    parser.add_argument("--device", default=defaults.device, choices=["cpu", "cuda"])
    parser.add_argument("--sample-fps", type=float, default=defaults.sample_fps)
    parser.add_argument("--hash-threshold", type=int, default=defaults.hash_threshold)
    parser.add_argument("--max-width", type=int, default=defaults.max_width)
    parser.add_argument("--chunk-mode", default=defaults.chunk_mode, choices=["auto", "on", "off"])
    parser.add_argument("--chunk-threshold-seconds", type=float, default=defaults.chunk_threshold_sec, help="Auto-chunk videos at or above this duration.")
    parser.add_argument("--chunk-seconds", type=float, default=defaults.chunk_sec, help="Window length in seconds when chunking.")
    parser.add_argument("--chunk-overlap-seconds", type=float, default=defaults.overlap_sec, help="Overlap in seconds between adjacent windows.")
    parser.add_argument(
        "--output-language", "--language",
        dest="output_language",
        default=defaults.output_language,
        choices=list(SUPPORTED_LANGUAGES),
        help="Language for generated storyboard text and HTML labels (en = English, es = Spanish).",
    )
    parser.add_argument("--model", default=defaults.model)
    parser.add_argument("--attach", "--server", dest="attach", default=defaults.attach, help="Optional running OpenCode server URL (passed as --server).")
    parser.add_argument("--skip-prep", action="store_true", help="Reuse existing transcript.json and candidate_frames.json (video only)")
    parser.add_argument("--force-rechunk", action="store_true", help="Ignore cached chunk JSON and regenerate every time window.")
    parser.add_argument("--max-retries", type=int, default=defaults.max_retries, help="Maximum retries after a retryable or validation failure.")
    parser.add_argument("--max-workers", type=int, default=defaults.max_workers, help="Maximum concurrent workers for images, bundle pass 1, and chunk windows.")
    parser.add_argument("--events-jsonl", action="store_true", help="Emit structured progress events as JSON lines on stdout (human logs suppressed).")
    return parser


def config_from_args(args: argparse.Namespace) -> PipelineConfig:
    return PipelineConfig(
        inputs_dir=args.inputs_dir,
        input_type=args.input_type,
        excluded_dir=args.excluded_dir,
        work_dir=args.work_dir,
        output_dir=args.output_dir,
        prompt_file=args.prompt_file,
        image_prompt_file=args.image_prompt_file,
        bundle_prompt_file=args.bundle_prompt_file,
        batch_mode=args.batch_mode,
        output_format=args.output_format,
        filename_mode=args.filename_mode,
        slug_max_length=args.slug_max_length,
        whisper_model=args.whisper_model,
        device=args.device,
        sample_fps=args.sample_fps,
        hash_threshold=args.hash_threshold,
        max_width=args.max_width,
        chunk_mode=args.chunk_mode,
        chunk_threshold_sec=args.chunk_threshold_seconds,
        chunk_sec=args.chunk_seconds,
        overlap_sec=args.chunk_overlap_seconds,
        output_language=args.output_language,
        model=args.model,
        attach=args.attach,
        skip_prep=args.skip_prep,
        force_rechunk=args.force_rechunk,
        max_retries=args.max_retries,
        max_workers=args.max_workers,
        events_jsonl=args.events_jsonl,
    )


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = config_from_args(args)
    try:
        config.validate()
    except ValueError as exc:
        parser.error(str(exc))

    inputs_dir = config.inputs_dir
    if not inputs_dir.is_dir():
        print(f"Missing inputs directory: {inputs_dir}", file=sys.stderr)
        sys.exit(1)

    videos = (
        sorted(p for p in inputs_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
        if config.input_type in ("auto", "video") else []
    )

    bundle_dirs: list[Path] = []
    if config.input_type in ("auto", "image"):
        if config.batch_mode == "bundle":
            loose_images = list_images(inputs_dir, recursive=False)
            bundle_dirs = sorted(p for p in inputs_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        else:
            loose_images = list_images(inputs_dir, recursive=True)
    else:
        loose_images = []

    bundle_targets: list[tuple[Path, list[str]]] = []
    bundle_video_only: list[tuple[Path, list[str]]] = []
    for bdir in bundle_dirs:
        has_images = bool(list_images(bdir, recursive=True))
        nested_videos = sorted(
            p.relative_to(bdir).as_posix()
            for p in bdir.rglob("*")
            if p.is_file() and p.suffix.lower() in VIDEO_EXTS
        )
        if has_images:
            bundle_targets.append((bdir, nested_videos))
        elif nested_videos:
            bundle_video_only.append((bdir, nested_videos))

    if not videos and not loose_images and not bundle_targets and not bundle_video_only:
        if config.input_type == "video":
            print(f"No videos found in {inputs_dir}")
        elif config.input_type == "image":
            print(f"No images found in {inputs_dir}")
        else:
            print(f"No videos or images found in {inputs_dir}")
        return

    if config.output_format == "md" and videos:
        print("Markdown output is only supported for image and bundle inputs; video output is HTML.", file=sys.stderr)
        sys.exit(1)

    if videos:
        if not config.prompt_file.is_file():
            print(f"Missing prompt file: {config.prompt_file}", file=sys.stderr)
            sys.exit(1)
        if not config.skip_prep and shutil.which("ffmpeg") is None:
            print("Could not find 'ffmpeg' on PATH. Install ffmpeg or use --skip-prep with cached inputs.", file=sys.stderr)
            sys.exit(1)

    needs_image_prompt = bool(loose_images) or bool(bundle_targets)
    if needs_image_prompt and not config.image_prompt_file.is_file():
        print(f"Missing image prompt file: {config.image_prompt_file}", file=sys.stderr)
        sys.exit(1)
    if bundle_targets and not config.bundle_prompt_file.is_file():
        print(f"Missing bundle prompt file: {config.bundle_prompt_file}", file=sys.stderr)
        sys.exit(1)

    if videos:
        excluded_files = (
            sorted(p.name for p in config.excluded_dir.iterdir() if p.is_file())
            if config.excluded_dir.is_dir() else []
        )
        base_instructions = config.prompt_file.read_text(encoding="utf-8")
        for vid in videos:
            process_video(
                video_path=vid,
                excluded_files=excluded_files,
                work_root=config.work_dir,
                output_root=config.output_dir,
                base_instructions=base_instructions,
                whisper_model=config.whisper_model,
                device=config.device,
                sample_fps=config.sample_fps,
                hash_threshold=config.hash_threshold,
                max_width=config.max_width,
                model=config.model,
                attach=config.attach,
                skip_prep=config.skip_prep,
                chunk_mode=config.chunk_mode,
                chunk_threshold_sec=config.chunk_threshold_sec,
                chunk_sec=config.chunk_sec,
                overlap_sec=config.overlap_sec,
                max_retries=config.max_retries,
                output_language=config.output_language,
                force_rechunk=config.force_rechunk,
                max_workers=config.max_workers,
                events_jsonl=config.events_jsonl,
            )

    if loose_images:
        image_instructions = config.image_prompt_file.read_text(encoding="utf-8")
        run_image_inputs(
            loose_images,
            source_root=inputs_dir,
            work_root=config.work_dir,
            output_root=config.output_dir,
            base_instructions=image_instructions,
            output_language=config.output_language,
            model=config.model,
            attach=config.attach,
            max_width=config.max_width,
            hash_threshold=config.hash_threshold,
            max_retries=config.max_retries,
            force_rechunk=config.force_rechunk,
            filename_mode=config.filename_mode,
            slug_max_length=config.slug_max_length,
            max_workers=config.max_workers,
            events_jsonl=config.events_jsonl,
        )

    if bundle_targets or bundle_video_only:
        main_reporter = Reporter(jsonl=config.events_jsonl)
        for bdir, nested_videos in bundle_video_only:
            main_reporter.log(
                f"[bundle] Skipping {bdir.name}: no images found (video files inside bundles are not supported in M2).",
                event="bundle_unsupported_input",
                kind="image_bundle",
                bundle=bdir.name,
                ignored_files=nested_videos,
            )
        if bundle_targets:
            image_instructions = config.image_prompt_file.read_text(encoding="utf-8")
            bundle_instructions = config.bundle_prompt_file.read_text(encoding="utf-8")
            for bdir, nested_videos in bundle_targets:
                if nested_videos:
                    main_reporter.log(
                        f"[bundle] {bdir.name}: ignoring {len(nested_videos)} video file(s) inside bundle (images-only bundles in M2).",
                        event="bundle_unsupported_input",
                        kind="image_bundle",
                        bundle=bdir.name,
                        ignored_files=nested_videos,
                    )
                run_bundle_job(
                    bdir,
                    bundle_name=bdir.name,
                    work_root=config.work_dir,
                    output_root=config.output_dir,
                    image_instructions=image_instructions,
                    bundle_instructions=bundle_instructions,
                    output_language=config.output_language,
                    model=config.model,
                    attach=config.attach,
                    max_width=config.max_width,
                    hash_threshold=config.hash_threshold,
                    max_retries=config.max_retries,
                    force_rechunk=config.force_rechunk,
                    filename_mode=config.filename_mode,
                    slug_max_length=config.slug_max_length,
                    max_workers=config.max_workers,
                    events_jsonl=config.events_jsonl,
                )


__all__ = ["build_parser", "config_from_args", "main"]
