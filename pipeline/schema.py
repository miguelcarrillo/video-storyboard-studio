"""Canonical normalized item schema shared by video moments and future image notes.

This module intentionally has no imports from ``build_storyboard`` so it can be
used by UI adapters, batch bundling (M2), and wiki synthesis (M3) without pulling
in media/whisper dependencies.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, TypedDict

NORMALIZED_SCHEMA_VERSION = 1

SUPPORTED_LANGUAGES = ("en", "es")

ALLOWED_CATEGORIES = {
    "Concept",
    "Definition",
    "Process/Workflow",
    "Instructions",
    "Pitfall",
    "Comparison",
    "Reference/Bibliography",
    "Diagram",
}

ITEM_KINDS = ("video_moment", "image_note")

# Canonical output field order for a normalized item.
NORMALIZED_ITEM_FIELDS = (
    "schema_version",
    "kind",
    "source",
    "category",
    "title",
    "summary",
    "sub_points",
    "timestamp",
    "seconds",
    "captured_at",
    "asset",
    "transcript_excerpt",
    "selection_rationale",
    "language",
    "tags",
)

REQUIRED_FIELDS = ("schema_version", "kind", "source", "category", "title", "summary")

# Bundle document contract produced by M2 pass-2 synthesis (pipeline/bundle.py).
BUNDLE_ITEM_FIELDS = (
    "category",
    "title",
    "summary",
    "sub_points",
    "tags",
    "source_refs",
    "selection_rationale",
)

BUNDLE_DOCUMENT_FIELDS = (
    "title",
    "overall_summary",
    "tags",
    "items",
    "sources",
    "bundle_name",
)


class NormalizedItem(TypedDict):
    schema_version: int
    kind: str
    source: str
    category: str
    title: str
    summary: str
    sub_points: list[str]
    timestamp: str | None
    seconds: float | None
    captured_at: str | None
    asset: str | None
    transcript_excerpt: str
    selection_rationale: str
    language: str
    tags: list[str]


def normalize_category(raw_cat: object) -> str:
    if isinstance(raw_cat, str):
        for allowed in ALLOWED_CATEGORIES:
            if raw_cat.strip().lower() == allowed.lower():
                return allowed
    return "Concept"


def _clean_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _optional_text(value: object) -> str | None:
    text = _clean_text(value)
    return text or None


def _clean_list(value: object) -> list[str]:
    if value is None:
        return []
    entries: list[object] = value if isinstance(value, list) else [value]
    out: list[str] = []
    for entry in entries:
        text = _clean_text(entry)
        if text:
            out.append(text)
    return out


def _optional_seconds(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or result < 0:
        return None
    return result


def normalize_item(raw: Mapping[str, Any]) -> NormalizedItem:
    """Validate and canonicalize a normalized item (video moment or image note).

    Raises:
        ValueError: if required contract fields are missing or invalid.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("Normalized item must be a mapping.")

    schema_version = raw.get("schema_version", NORMALIZED_SCHEMA_VERSION)
    if schema_version != NORMALIZED_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported normalized schema_version: {schema_version!r} "
            f"(expected {NORMALIZED_SCHEMA_VERSION})."
        )

    kind = _clean_text(raw.get("kind"))
    if kind not in ITEM_KINDS:
        raise ValueError(f"Unsupported normalized item kind: {kind!r} (expected one of {ITEM_KINDS}).")

    source = _clean_text(raw.get("source"))
    if not source:
        raise ValueError("Normalized item requires a non-empty 'source'.")

    title = _clean_text(raw.get("title"))
    if not title:
        raise ValueError("Normalized item requires a non-empty 'title'.")

    summary = _clean_text(raw.get("summary"))

    language = _clean_text(raw.get("language") or "en")
    if language not in SUPPORTED_LANGUAGES:
        language = "en"

    item: NormalizedItem = {
        "schema_version": NORMALIZED_SCHEMA_VERSION,
        "kind": kind,
        "source": source,
        "category": normalize_category(raw.get("category")),
        "title": title,
        "summary": summary,
        "sub_points": _clean_list(raw.get("sub_points")),
        "timestamp": _optional_text(raw.get("timestamp")),
        "seconds": _optional_seconds(raw.get("seconds")),
        "captured_at": _optional_text(raw.get("captured_at")),
        "asset": _optional_text(raw.get("asset")),
        "transcript_excerpt": _clean_text(raw.get("transcript_excerpt")),
        "selection_rationale": _clean_text(raw.get("selection_rationale")),
        "language": language,
        "tags": _clean_list(raw.get("tags")),
    }
    return item


def normalized_item_from_moment(
    moment: Mapping[str, Any],
    *,
    source: str,
    language: str = "en",
) -> NormalizedItem:
    """Adapt a v1 storyboard moment (``speech_summary``/``frame_file``) to the normalized contract."""
    return normalize_item({
        "schema_version": NORMALIZED_SCHEMA_VERSION,
        "kind": "video_moment",
        "source": source,
        "category": moment.get("category"),
        "title": moment.get("title"),
        "summary": moment.get("speech_summary", moment.get("summary", "")),
        "sub_points": moment.get("sub_points", []),
        "timestamp": moment.get("timestamp"),
        "seconds": moment.get("seconds"),
        "captured_at": moment.get("captured_at"),
        "asset": moment.get("frame_file", moment.get("asset")),
        "transcript_excerpt": moment.get("transcript_excerpt", ""),
        "selection_rationale": moment.get("selection_rationale", ""),
        "language": language,
        "tags": moment.get("tags", []),
    })
