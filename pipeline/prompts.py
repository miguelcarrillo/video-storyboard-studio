"""Prompt construction helpers shared by video, image, and bundle pipelines."""

from __future__ import annotations

import json
from pathlib import Path

from pipeline.schema import ALLOWED_CATEGORIES, SUPPORTED_LANGUAGES

# Exact video language rules (kept compatible with v1 prompt behavior).
LANGUAGE_RULES = {
    "en": (
        "OUTPUT LANGUAGE (English): Write every human-readable text field in English "
        "(video_title, overall_summary, each moment's title, speech_summary, sub_points, "
        "transcript_excerpt, selection_rationale, and trajectory entries), translating and "
        "paraphrasing source content when it is in another language. Keep JSON keys and the "
        "allowed category values exactly as specified in English.\n"
    ),
    "es": (
        "OUTPUT LANGUAGE (Spanish / Español): Write every human-readable text field in Spanish "
        "(video_title, overall_summary, each moment's title, speech_summary, sub_points, "
        "transcript_excerpt, selection_rationale, and trajectory entries), translating and "
        "paraphrasing source content when it is in another language. Preserve technical terms, "
        "code identifiers, and product names where natural. Keep JSON keys and the allowed "
        "category values exactly as specified in English.\n"
    ),
}

_LANGUAGE_LABELS = {
    "en": ("English", "in English"),
    "es": ("Spanish / Español", "in Spanish"),
}


def output_language_rule(language: str, fields: str) -> str:
    lang = language if language in SUPPORTED_LANGUAGES else "en"
    label, name = _LANGUAGE_LABELS[lang]
    return (
        f"OUTPUT LANGUAGE ({label}): Write every human-readable text field {name} "
        f"({fields}), translating and paraphrasing source content when it is in another "
        "language. Preserve technical terms, code identifiers, and product names where natural. "
        "Keep JSON keys and the allowed category values exactly as specified in English.\n"
    )


IMAGE_FIELDS = (
    "note_title, items[].title, items[].summary, items[].sub_points, items[].tags, "
    "items[].selection_rationale, and trajectory entries"
)


def build_image_agent_prompt(
    base_instructions: str,
    *,
    image_path: Path,
    source_name: str,
    captured_at: str,
    output_language: str = "en",
    repair_error: str | None = None,
) -> str:
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    language_rule = output_language_rule(language, IMAGE_FIELDS)
    payload = {
        "image_file": str(Path(image_path).resolve()),
        "source_name": source_name,
        "captured_at": captured_at,
        "allowed_categories": sorted(ALLOWED_CATEGORIES),
    }
    repair_block = ""
    if repair_error:
        repair_block = (
            f"\nPREVIOUS ATTEMPT ERROR: {repair_error}\n"
            "Return ONLY a single valid JSON object matching the required image-note keys.\n"
        )
    return (
        f"{base_instructions}\n\n{language_rule}{repair_block}\n"
        "Respond with ONLY valid JSON (no markdown fences, no extra commentary).\n\n"
        f"INPUT DATA:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


BUNDLE_FIELDS = (
    "title, overall_summary, items[].title, items[].summary, items[].sub_points, "
    "items[].tags, items[].selection_rationale, tags, and trajectory entries"
)


def build_bundle_agent_prompt(
    base_instructions: str,
    *,
    bundle_name: str,
    items: list[dict],
    sources: list[str],
    output_language: str = "en",
    repair_error: str | None = None,
) -> str:
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    language_rule = output_language_rule(language, BUNDLE_FIELDS)
    payload_items = [
        {
            "source": item.get("source"),
            "category": item.get("category"),
            "title": item.get("title"),
            "summary": item.get("summary"),
            "sub_points": item.get("sub_points", []),
            "tags": item.get("tags", []),
        }
        for item in items
    ]
    payload = {
        "bundle_name": bundle_name,
        "allowed_categories": sorted(ALLOWED_CATEGORIES),
        "sources": sources,
        "items": payload_items,
    }
    repair_block = ""
    if repair_error:
        repair_block = (
            f"\nPREVIOUS ATTEMPT ERROR: {repair_error}\n"
            "Return ONLY a single valid JSON object with valid source_refs from the provided sources.\n"
        )
    return (
        f"{base_instructions}\n\n{language_rule}{repair_block}\n"
        "Respond with ONLY valid JSON (no markdown fences, no extra commentary).\n\n"
        f"INPUT DATA:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )
