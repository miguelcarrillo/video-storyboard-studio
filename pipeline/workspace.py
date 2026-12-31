"""Kind-namespaced work directories (videos/, images/, bundles/).

New runs write to ``<work_root>/<kind>/<name>`` so a video, image and bundle
with the same stem never collide. Legacy flat directories from older versions
are still reused when they already contain pipeline cache artifacts.
"""

from __future__ import annotations

from pathlib import Path

VIDEO_KIND = "videos"
IMAGE_KIND = "images"
BUNDLE_KIND = "bundles"


def _resolve(work_root: Path | str, kind: str, name: str, markers: tuple[str, ...]) -> Path:
    root = Path(work_root)
    target = root / kind / name
    if target.exists():
        return target
    legacy = root / name
    if legacy.is_dir() and any((legacy / marker).exists() for marker in markers):
        return legacy
    return target


def video_work_dir(work_root: Path | str, stem: str) -> Path:
    return _resolve(work_root, VIDEO_KIND, stem, ("transcript.json", "frames", "chunks", "storyboard.json"))


def image_work_dir(work_root: Path | str, stem: str) -> Path:
    return _resolve(work_root, IMAGE_KIND, stem, ("items", "items.json", "trajectory.json"))


def bundle_work_dir(work_root: Path | str, name: str) -> Path:
    return _resolve(work_root, BUNDLE_KIND, name, ("bundle.json", "items_pass1.json", "bundle_result.json", "items"))


def inbox_logs_dir(work_root: Path | str, kind: str, slug: str) -> Path:
    return Path(work_root) / "_logs" / kind / slug


__all__ = [
    "BUNDLE_KIND",
    "IMAGE_KIND",
    "VIDEO_KIND",
    "bundle_work_dir",
    "image_work_dir",
    "inbox_logs_dir",
    "video_work_dir",
]
