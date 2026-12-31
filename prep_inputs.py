import argparse
import json
import shutil
import sys
from pathlib import Path

from pipeline.config import (
    DEFAULT_HASH_THRESHOLD,
    DEFAULT_MAX_WIDTH,
    DEFAULT_SAMPLE_FPS,
)
from pipeline.video import (
    VIDEO_EXTS,
    extract_audio,
    extract_candidate_frames,
    transcribe_audio,
)


def prepare_video(
    video_path: Path,
    work_root: Path,
    whisper_model: str,
    device: str,
    fps: float,
    hash_threshold: int,
    max_width: int = DEFAULT_MAX_WIDTH,
) -> None:
    stem = video_path.stem
    v_dir = work_root / stem
    frames_dir = v_dir / "frames"
    wav_path = v_dir / "audio.wav"
    v_dir.mkdir(parents=True, exist_ok=True)

    extract_audio(video_path, wav_path)
    frames = extract_candidate_frames(
        video_path,
        frames_dir,
        sample_fps=fps,
        hash_threshold=hash_threshold,
        max_width=max_width,
    )
    transcript = transcribe_audio(wav_path, model_size=whisper_model, device=device)

    (v_dir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    (v_dir / "candidate_frames.json").write_text(json.dumps(frames, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared {stem}: {len(transcript)} transcript segments, {len(frames)} candidate frames.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare audio, transcript, and deduplicated candidate frames (shared pipeline preprocessing).")
    parser.add_argument("--videos-dir", type=Path, default=Path("videos"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--whisper-model", default="base")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--fps", "--sample-fps", dest="fps", type=float, default=DEFAULT_SAMPLE_FPS)
    parser.add_argument("--hash-threshold", type=int, default=DEFAULT_HASH_THRESHOLD)
    parser.add_argument("--max-width", type=int, default=DEFAULT_MAX_WIDTH)
    args = parser.parse_args()

    if args.fps <= 0:
        parser.error("--fps/--sample-fps must be greater than 0")
    if args.hash_threshold < 0:
        parser.error("--hash-threshold must be >= 0")
    if args.max_width <= 0:
        parser.error("--max-width must be greater than 0")

    if not args.videos_dir.is_dir():
        print(f"Missing videos directory: {args.videos_dir}", file=sys.stderr)
        sys.exit(1)

    videos = sorted(p for p in args.videos_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    if not videos:
        print(f"No videos found in {args.videos_dir}")
        return

    if shutil.which("ffmpeg") is None:
        print("Could not find 'ffmpeg' on PATH.", file=sys.stderr)
        sys.exit(1)

    for vid in videos:
        prepare_video(
            vid,
            args.work_dir,
            args.whisper_model,
            args.device,
            args.fps,
            args.hash_threshold,
            args.max_width,
        )


if __name__ == "__main__":
    main()
