"""Markdown + YAML frontmatter rendering for image notes and bundle guides."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable


def _yaml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_yaml_value(item) for item in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def render_frontmatter(fields: dict[str, Any]) -> str:
    lines = ["---"]
    for key, value in fields.items():
        if value is None:
            continue
        lines.append(f"{key}: {_yaml_value(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def _unique(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _render_item_body(item: dict[str, Any], heading: str | None = None, heading_level: int = 2) -> list[str]:
    lines: list[str] = []
    if heading:
        lines.extend([f"{'#' * heading_level} {heading}", ""])
    summary = str(item.get("summary") or "").strip()
    if summary:
        lines.extend([summary, ""])
    sub_points = [str(point).strip() for point in (item.get("sub_points") or []) if str(point).strip()]
    if sub_points:
        lines.extend(f"- {point}" for point in sub_points)
        lines.append("")
    return lines


def render_image_markdown(
    note_title: str,
    *,
    source: str,
    captured_at: str,
    items: list[dict[str, Any]],
    kind: str = "image_note",
    schema_version: int = 1,
    generated_by: str = "video-storyboard-studio",
) -> str:
    """Render one clean Markdown note for an image (one or multiple extracted items)."""
    categories = _unique(str(item.get("category") or "") for item in items)
    primary_category = categories[0] if categories else "Concept"
    tags: list[str] = []
    for item in items:
        tags.extend(str(tag) for tag in (item.get("tags") or []))
    tags = _unique(tags)

    frontmatter_fields: dict[str, Any] = {
        "source": source,
        "captured_at": captured_at,
        "category": primary_category,
    }
    if len(categories) > 1:
        frontmatter_fields["categories"] = categories
    frontmatter_fields.update({
        "tags": tags,
        "kind": kind,
        "schema_version": schema_version,
        "generated_by": generated_by,
    })

    title = str(note_title or "").strip()
    if not title:
        title = str(items[0].get("title") or "").strip() if items else ""
    if not title:
        title = Path(source).stem or "Image Note"

    lines: list[str] = [f"# {title}", ""]
    if len(items) == 1:
        lines.extend(_render_item_body(items[0], heading=None))
    else:
        for item in items:
            item_title = str(item.get("title") or "Untitled").strip()
            lines.extend(_render_item_body(item, heading=item_title, heading_level=2))

    body = "\n".join(lines).rstrip() + "\n"
    return render_frontmatter(frontmatter_fields) + body


CATEGORY_ORDER = [
    "Concept",
    "Definition",
    "Process/Workflow",
    "Instructions",
    "Comparison",
    "Pitfall",
    "Reference/Bibliography",
    "Diagram",
]

CATEGORY_LABELS = {
    "en": {category: category for category in CATEGORY_ORDER},
    "es": {
        "Concept": "Concepto",
        "Definition": "Definición",
        "Process/Workflow": "Proceso/Flujo de trabajo",
        "Instructions": "Instrucciones",
        "Comparison": "Comparación",
        "Pitfall": "Error común",
        "Reference/Bibliography": "Referencia/Bibliografía",
        "Diagram": "Diagrama",
    },
}

SOURCES_LABEL = {"en": "Sources", "es": "Fuentes"}


def _clean_storyboard_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def render_storyboard_markdown(
    storyboard: dict[str, Any],
    *,
    output_language: str = "en",
) -> str:
    """Render the storyboard cards as one Markdown document (HTML text minus images).

    The body mirrors the HTML storyboard: page title, then one `##` section per
    card with its localized category, timestamp, index, summary and sub-points.
    Image/frame references and selection rationales are omitted.
    """
    language = output_language if output_language in CATEGORY_LABELS else "en"
    labels = CATEGORY_LABELS[language]
    title = _clean_storyboard_text(storyboard.get("video_title")) or "Storyboard"
    raw_moments = storyboard.get("moments")
    moments = [m for m in raw_moments if isinstance(m, dict)] if isinstance(raw_moments, list) else []
    total = len(moments)
    lines: list[str] = [f"# {title}", ""]
    for idx, moment in enumerate(moments, start=1):
        card_title = _clean_storyboard_text(moment.get("title")) or "Untitled"
        timestamp = _clean_storyboard_text(moment.get("timestamp"))
        category_raw = _clean_storyboard_text(moment.get("category")) or "Concept"
        category = labels.get(category_raw, category_raw)
        meta = [category]
        if timestamp:
            meta.append(timestamp)
        if total:
            meta.append(f"#{idx} / {total}")
        lines.extend([f"## {card_title}", "", "*" + " · ".join(meta) + "*", ""])
        speech = _clean_storyboard_text(moment.get("speech_summary"))
        raw_points = moment.get("sub_points") or []
        if not isinstance(raw_points, list):
            raw_points = [raw_points]
        points = [str(point).strip() for point in raw_points if str(point).strip()]
        if speech and not (points and speech == " ".join(points)):
            lines.extend([speech, ""])
        if points:
            lines.extend(f"- {point}" for point in points)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_bundle_markdown(
    bundle: dict[str, Any],
    *,
    sources: list[str],
    language: str = "en",
    schema_version: int = 1,
    generated_by: str = "video-storyboard-studio",
) -> str:
    """Render a merged topic bundle as Markdown with YAML frontmatter."""
    lang = language if language in CATEGORY_LABELS else "en"
    items = [item for item in (bundle.get("items") or []) if isinstance(item, dict)]
    unique_sources = _unique(sources)
    categories = [category for category in CATEGORY_ORDER if any(item.get("category") == category for item in items)]
    extra_categories = _unique(
        str(item.get("category") or "") for item in items if item.get("category") not in CATEGORY_ORDER
    )
    categories.extend(extra_categories)

    tags: list[str] = [str(tag) for tag in (bundle.get("tags") or [])]
    for item in items:
        tags.extend(str(tag) for tag in (item.get("tags") or []))
    tags = _unique(tags)

    title = str(bundle.get("title") or "").strip() or "Topic Guide"
    frontmatter_fields: dict[str, Any] = {
        "title": title,
        "sources": unique_sources,
        "categories": categories,
        "tags": tags,
        "kind": "bundle",
        "schema_version": schema_version,
        "generated_by": generated_by,
    }
    lines: list[str] = [f"# {title}", ""]
    overall_summary = str(bundle.get("overall_summary") or "").strip()
    if overall_summary:
        lines.extend([overall_summary, ""])

    labels = CATEGORY_LABELS[lang]
    sources_word = SOURCES_LABEL[lang]
    for category in categories:
        section_items = [item for item in items if item.get("category") == category]
        if not section_items:
            continue
        lines.extend([f"## {labels.get(category, category)}", ""])
        for item in section_items:
            item_title = str(item.get("title") or "Untitled").strip()
            lines.extend([f"### {item_title}", ""])
            summary = str(item.get("summary") or "").strip()
            if summary:
                lines.extend([summary, ""])
            sub_points = [str(point).strip() for point in (item.get("sub_points") or []) if str(point).strip()]
            if sub_points:
                lines.extend(f"- {point}" for point in sub_points)
                lines.append("")
            refs = [str(ref).strip() for ref in (item.get("source_refs") or []) if str(ref).strip()]
            if refs:
                lines.extend([f"*{sources_word}: {', '.join(refs)}*", ""])

    body = "\n".join(lines).rstrip() + "\n"
    return render_frontmatter(frontmatter_fields) + body


def render_note_trajectory_md(title: str, traj: dict[str, Any]) -> str:
    lines = [
        f"# Trajectory Log — {title}",
        "",
        "## Sources Used",
        *(f"- {s}" for s in traj.get("sources_used", [])),
        "",
        "## Sources Ignored",
        *(f"- {s}" for s in traj.get("sources_ignored", [])),
        "",
        "## Key Decisions",
        *(f"- {d}" for d in traj.get("key_decisions", [])),
        "",
        "## Uncertainties & Timing Notes",
        *(f"- {u}" for u in traj.get("uncertainties", [])),
        "",
    ]
    rationales = traj.get("moment_rationales") or traj.get("item_rationales") or []
    if rationales:
        lines.append("## Item Rationales")
        for entry in rationales:
            label = entry.get("source") or entry.get("timestamp") or ""
            title_text = entry.get("title") or ""
            rationale = entry.get("rationale") or entry.get("selection_rationale") or ""
            lines.append(f"- `{label}` **{title_text}**: {rationale}")
        lines.append("")
    return "\n".join(lines)
