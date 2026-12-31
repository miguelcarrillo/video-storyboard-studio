"""CLI for the M3 periodic inbox processor: ``python -m pipeline inbox``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pipeline.config import (
    DEFAULT_CHUNK_MODE,
    DEFAULT_CHUNK_OVERLAP_SEC,
    DEFAULT_CHUNK_SEC,
    DEFAULT_CHUNK_THRESHOLD_SEC,
    DEFAULT_DEVICE,
    DEFAULT_FILENAME_MODE,
    DEFAULT_HASH_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_WIDTH,
    DEFAULT_MAX_WORKERS,
    DEFAULT_MOC_MIN_NOTES,
    DEFAULT_OUTPUT_LANGUAGE,
    DEFAULT_SAMPLE_FPS,
    DEFAULT_SLUG_MAX_LENGTH,
    DEFAULT_WHISPER_MODEL,
)
from pipeline.errors import PipelineCancelled
from pipeline.inbox import InboxRequest, init_hub, process_inbox
from pipeline.naming import FILENAME_MODES
from pipeline.schema import SUPPORTED_LANGUAGES


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pipeline inbox",
        description=(
            "Process inbox/ captures into an Obsidian-compatible multi-domain wiki with "
            "idempotent state tracking, domain routing, wikilinks and MOC indexes."
        ),
    )
    parser.add_argument("--root", type=Path, default=Path("."), help="Knowledge hub root directory (relative paths below resolve under it).")
    parser.add_argument("--inbox-dir", type=Path, default=Path("inbox"))
    parser.add_argument("--processed-dir", type=Path, default=Path("processed"))
    parser.add_argument("--domains-dir", type=Path, default=Path("domains"))
    parser.add_argument("--shared-dir", type=Path, default=Path("shared"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--state-file", type=Path, default=Path("state.json"))
    parser.add_argument("--excluded-dir", type=Path, default=Path("excluded"))
    parser.add_argument("--prompt-file", type=Path, default=Path("prompts/agent_final.md"))
    parser.add_argument("--image-prompt-file", type=Path, default=Path("prompts/screenshot_final.md"))
    parser.add_argument("--bundle-prompt-file", type=Path, default=Path("prompts/bundle_final.md"))
    parser.add_argument("--init", action="store_true", help="Scaffold inbox/processed/domains/shared/work and starter CONTEXT_INDEX.md, then exit.")
    parser.add_argument("--domain", action="append", default=[], help="Domain name to include in the starter CONTEXT_INDEX.md when using --init (repeatable).")
    parser.add_argument("--dry-run", action="store_true", help="List what would be processed without running extraction or writing outputs.")
    parser.add_argument("--force", action="store_true", help="Reprocess items even when their content hash is unchanged in state.json.")
    parser.add_argument("--no-archive", dest="archive", action="store_false", default=True, help="Leave raw inputs in inbox/ instead of moving them to processed/.")
    parser.add_argument("--output-language", "--language", dest="output_language", default=DEFAULT_OUTPUT_LANGUAGE, choices=list(SUPPORTED_LANGUAGES))
    parser.add_argument("--model", default=None)
    parser.add_argument("--attach", "--server", dest="attach", default=None, help="Optional running OpenCode server URL (passed as --server).")
    parser.add_argument("--whisper-model", default=DEFAULT_WHISPER_MODEL)
    parser.add_argument("--device", default=DEFAULT_DEVICE, choices=["cpu", "cuda"])
    parser.add_argument("--sample-fps", type=float, default=DEFAULT_SAMPLE_FPS)
    parser.add_argument("--hash-threshold", type=int, default=DEFAULT_HASH_THRESHOLD)
    parser.add_argument("--max-width", type=int, default=DEFAULT_MAX_WIDTH)
    parser.add_argument("--skip-prep", action="store_true")
    parser.add_argument("--chunk-mode", default=DEFAULT_CHUNK_MODE, choices=["auto", "on", "off"])
    parser.add_argument("--chunk-threshold-seconds", type=float, default=DEFAULT_CHUNK_THRESHOLD_SEC)
    parser.add_argument("--chunk-seconds", type=float, default=DEFAULT_CHUNK_SEC)
    parser.add_argument("--chunk-overlap-seconds", type=float, default=DEFAULT_CHUNK_OVERLAP_SEC)
    parser.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES)
    parser.add_argument("--max-workers", type=int, default=DEFAULT_MAX_WORKERS, help="Maximum concurrent local workers for image extraction, chunk windows and bundle pass 1.")
    parser.add_argument("--force-rechunk", action="store_true")
    parser.add_argument("--filename-mode", default=DEFAULT_FILENAME_MODE, choices=list(FILENAME_MODES))
    parser.add_argument("--slug-max-length", type=int, default=DEFAULT_SLUG_MAX_LENGTH)
    parser.add_argument("--moc-min-notes", type=int, default=DEFAULT_MOC_MIN_NOTES, help="Topic tags with at least this many notes get a MOC index note.")
    parser.add_argument("--default-domain", default="unclassified", help="Fallback domain for unclassified items with no keyword match.")
    parser.add_argument("--quiet", action="store_true", help="Suppress human/JSONL stdout output (events still go to callbacks).")
    parser.add_argument("--events-jsonl", action="store_true", help="Emit inbox + extraction events as JSON lines on stdout instead of human logs.")
    return parser


def request_from_args(args: argparse.Namespace) -> InboxRequest:
    return InboxRequest(
        root=args.root,
        inbox_dir=args.inbox_dir,
        processed_dir=args.processed_dir,
        domains_dir=args.domains_dir,
        shared_dir=args.shared_dir,
        work_dir=args.work_dir,
        state_file=args.state_file,
        video_prompt_file=args.prompt_file,
        image_prompt_file=args.image_prompt_file,
        bundle_prompt_file=args.bundle_prompt_file,
        excluded_dir=args.excluded_dir,
        output_language=args.output_language,
        model=args.model,
        attach=args.attach,
        whisper_model=args.whisper_model,
        device=args.device,
        sample_fps=args.sample_fps,
        hash_threshold=args.hash_threshold,
        max_width=args.max_width,
        skip_prep=args.skip_prep,
        chunk_mode=args.chunk_mode,
        chunk_threshold_sec=args.chunk_threshold_seconds,
        chunk_sec=args.chunk_seconds,
        overlap_sec=args.chunk_overlap_seconds,
        max_retries=args.max_retries,
        force_rechunk=args.force_rechunk,
        max_workers=args.max_workers,
        filename_mode=args.filename_mode,
        slug_max_length=args.slug_max_length,
        archive=args.archive,
        force=args.force,
        dry_run=args.dry_run,
        moc_min_notes=args.moc_min_notes,
        default_domain=args.default_domain,
        quiet=args.quiet,
        events_jsonl=args.events_jsonl,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.sample_fps <= 0:
        parser.error("--sample-fps must be greater than 0")
    if args.max_width <= 0:
        parser.error("--max-width must be greater than 0")
    if args.hash_threshold < 0:
        parser.error("--hash-threshold must be >= 0")
    if args.max_retries < 0:
        parser.error("--max-retries must be >= 0")
    if args.max_workers < 1:
        parser.error("--max-workers must be >= 1")
    if args.slug_max_length <= 0:
        parser.error("--slug-max-length must be greater than 0")
    if args.chunk_threshold_seconds <= 0:
        parser.error("--chunk-threshold-seconds must be greater than 0")
    if args.chunk_seconds <= 0:
        parser.error("--chunk-seconds must be greater than 0")
    if args.chunk_overlap_seconds < 0:
        parser.error("--chunk-overlap-seconds must be >= 0")
    if args.chunk_seconds <= args.chunk_overlap_seconds:
        parser.error("--chunk-seconds must be greater than --chunk-overlap-seconds")
    if args.moc_min_notes <= 0:
        parser.error("--moc-min-notes must be greater than 0")

    request = request_from_args(args)
    if args.init:
        from pipeline import bridges as bridge_core

        result = init_hub(request, domains=args.domain or None)
        written = bridge_core.write_bridge_templates(request.shared_path)
        print(f"Knowledge hub ready at {result['root']}")
        for key in ("inbox", "processed", "domains", "shared", "work", "logs", "context_index", "state_file"):
            if key in result["paths"]:
                print(f"  {key}: {result['paths'][key]}")
        for target, path in written.items():
            if target != "readme":
                print(f"  adapter[{target}]: {path}")
        return 0

    try:
        summary = process_inbox(request)
    except PipelineCancelled:
        print("Inbox processing cancelled.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"Inbox processing failed: {exc}", file=sys.stderr)
        return 1
    return 1 if summary.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
