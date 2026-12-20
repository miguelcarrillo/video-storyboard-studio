# Normalized Item Schema (v1)

The canonical contract between extraction (video moments now; screenshot/image notes in M2), batch merging, and wiki synthesis (M3). Implemented in `pipeline/schema.py`:

- `normalize_item(raw)` validates/coerces a mapping into the canonical shape.
- `normalized_item_from_moment(moment, source=..., language=...)` adapts a v1 storyboard moment (`speech_summary` / `frame_file`) to this contract.
- `NORMALIZED_SCHEMA_VERSION = 1`, `NORMALIZED_ITEM_FIELDS`, `ITEM_KINDS`, `ALLOWED_CATEGORIES`, `SUPPORTED_LANGUAGES`.

## Fields

| Field | Type | Notes |
| --- | --- | --- |
| `schema_version` | `int` | Must be `1`. |
| `kind` | `str` | `video_moment` or `image_note` (M2). |
| `source` | `str` | Source file/relative path; required, non-empty. |
| `category` | `str` | One of the 8 canonical English categories; unknown values normalize to `Concept`. |
| `title` | `str` | Generalized heading; required, non-empty. |
| `summary` | `str` | Canonical takeaway (`speech_summary` for video moments). |
| `sub_points` | `list[str]` | Optional concise sub-beats / bullets. |
| `timestamp` | `str \| null` | Video timestamp or range (e.g. `01:27–01:32`); `null` for images. |
| `seconds` | `float \| null` | Primary/start seconds for ordering; finite, non-negative, or `null`. |
| `captured_at` | `str \| null` | Screenshot capture timestamp in M2 if known. |
| `asset` | `str \| null` | Representative frame filename (video) or image path (M2). |
| `transcript_excerpt` | `str` | Audit evidence for video; empty for images. |
| `selection_rationale` | `str` | Audit rationale; not rendered on cards. |
| `language` | `str` | `en` or `es`; unknown values normalize to `en`. |
| `tags` | `list[str]` | Freeform tags for wiki routing/linking. |

## Notes

- Serialization is UTF-8 JSON; key order follows `NORMALIZED_ITEM_FIELDS`.
- Existing `storyboard.json` v1 remains unchanged for backwards compatibility; consumers can adapt moments with `normalized_item_from_moment`.
- M2 image extraction should emit `kind: "image_note"` with `source`, `summary`, `captured_at`, `asset`, and `tags`; M2 batch pass 2 / M3 wiki synthesis should consume only normalized items.
