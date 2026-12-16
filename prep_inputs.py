import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import imagehash
from faster_whisper import WhisperModel
from PIL import Image

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}


def run_cmd(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(res.stderr or res.stdout)


def format_mmss(sec: float) -> str:
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def prepare_video(video_path: Path, work_root: Path, whisper_model: str, device: str, fps: float, hash_threshold: int) -> None:
    stem = video_path.stem
    v_dir = work_root / stem
    frames_dir = v_dir / "frames"
    wav_path = v_dir / "audio.wav"
    frames_dir.mkdir(parents=True, exist_ok=True)

    run_cmd(["ffmpeg", "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path)])
    run_cmd(["ffmpeg", "-y", "-i", str(video_path), "-vf", f"fps={fps},scale=1280:-2", "-q:v", "3", str(frames_dir / "raw_%05d.jpg")])

    kept = []
    prev_hash = None
    for idx, raw in enumerate(sorted(frames_dir.glob("raw_*.jpg"))):
        sec = round(idx / fps, 2)
        with Image.open(raw) as im:
            ph = imagehash.phash(im.convert("RGB"))
        diff = 64 if prev_hash is None else int(ph - prev_hash)
        if diff >= hash_threshold:
            name = f"frame_{len(kept):04d}_{int(sec):04d}s.jpg"
            shutil.move(str(raw), str(frames_dir / name))
            kept.append({"file": name, "seconds": sec, "timestamp": format_mmss(sec), "phash_diff_from_prev": diff})
            prev_hash = ph
        else:
            raw.unlink(missing_ok=True)

    compute_type = "int8" if device == "cpu" else "float16"
    model = WhisperModel(whisper_model, device=device, compute_type=compute_type)
    segments, _ = model.transcribe(str(wav_path), vad_filter=True)
    transcript = [
        {"start": round(s.start, 2), "end": round(s.end, 2), "timestamp": format_mmss(s.start), "text": s.text.strip()}
        for s in segments if s.text.strip()
    ]

    (v_dir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    (v_dir / "candidate_frames.json").write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared {stem}: {len(transcript)} transcript segments, {len(kept)} candidate frames.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare audio, transcript, and candidate frames for OpenCode.")
    parser.add_argument("--videos-dir", type=Path, default=Path("videos"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--whisper-model", default="base")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--fps", type=float, default=0.5)
    parser.add_argument("--hash-threshold", type=int, default=6)
    args = parser.parse_args()

    if not args.videos_dir.exists():
        print(f"Missing {args.videos_dir}", file=sys.stderr)
        sys.exit(1)

    for vid in sorted(p for p in args.videos_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS):
        prepare_video(vid, args.work_dir, args.whisper_model, args.device, args.fps, args.hash_threshold)


if __name__ == "__main__":
    main()
