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

## Image notes (M2)

- Standalone image extraction emits `kind: "image_note"` normalized items. An image may yield zero, one, or multiple items (`items` list) depending on complexity.
- Frontmatter in `output/<image>.md` uses the canonical `source`, `captured_at`, `category` (primary item category), optional `categories` when multiple, and `tags`, plus `kind`, `schema_version`, and `generated_by`.
- Pass-1 results are cached under `work/<image>/items/<slug>/` (`result.json`, `meta.json`, `image.jpg`, raw attempts).

## Bundle document (M2)

A topic folder bundle (`--batch-mode bundle`) emits a merged Markdown document with YAML frontmatter (`title`, `sources`, `categories`, `tags`, `kind: "bundle"`, `schema_version`, `generated_by`). Its canonical JSON (`work/<bundle>/bundle.json`) follows `BUNDLE_DOCUMENT_FIELDS`; each merged item follows `BUNDLE_ITEM_FIELDS`:

| Field | Type | Notes |
| --- | --- | --- |
| `category` | `str` | Canonical English category. |
| `title` | `str` | Generalized merged heading. |
| `summary` | `str` | Concise combined takeaway. |
| `sub_points` | `list[str]` | Optional bullets. |
| `tags` | `list[str]` | Lowercase keywords. |
| `source_refs` | `list[str]` | Required non-empty list of real source filenames from the bundle. |
| `selection_rationale` | `str` | Audit note; not rendered in Markdown. |

`bundle` documents also store `sources` (kept source files after pHash dedupe) and `bundle_name`; `pipeline/bundle.py::validate_bundle_response` rejects unknown `source_refs` and missing schema fields.

## Wiki notes (M3)

Inbox processing maps normalized video moments, image-note items and bundle items into atomic notes under `domains/<domain>/wiki/<Note Title>.md` (`pipeline/wiki.py`). Generated frontmatter:

| Field | Type | Notes |
| --- | --- | --- |
| `title` | `str` | Sanitized note title; equals the file basename so Obsidian `[[Note Title]]` resolves without aliases. |
| `kind` | `str` | `wiki_note` for atomic notes, `moc` for Map of Content indexes. |
| `domain` | `str` | Normalized domain folder name. |
| `category` | `str` | Canonical English category (from schema/bundle item). |
| `tags` | `list[str]` | Union of item tags; drives reciprocal wikilinks and MOC threshold (default 5 notes per tag). |
| `summary` | `str` | Concise takeaway; latest non-empty summary wins on same-title updates. |
| `sources` | `list[str]` | Processed source labels (bundle items include `(sources: ...)` refs). |
| `storyboards` | `list[str]` | Companion storyboard HTML filenames under `domains/<domain>/storyboards/`; rendered as `[Open Visual Storyboard](../storyboards/<file>)`. |
| `schema_version` | `int` | `1`. |
| `generated_by` | `str` | `video-storyboard-studio`; only generated notes are rewritten. |
| `updated_at` | `str` | ISO timestamp. |

Body sections: `## Key Points` (union bullets), `## Related` (valid reciprocal `[[Note Title]]` links within the same domain), `## Sources` (storyboard links + source labels). MOC notes use `kind: moc`, `topic`, `tags: [moc, <tag>]` and list member notes; they are excluded from note counts and linking. Companion HTML storyboards contain an idempotent `<section id="wiki-links">` backlink block pointing to `../wiki/<note-file>`.

## Domain memory/context/skill contracts (M4)

### `memory.json` (`pipeline/context.py`)

```json
{
  "version": 1,
  "domain": "backend-development",
  "updated_at": "ISO-8601",
  "baseline": [{"id": "use-fastapi", "title": "Use FastAPI", "details": "...", "sources": ["processed/..."], "tags": ["python"], "auto": false, "created_at": "...", "updated_at": "..."}],
  "experiments": [],
  "ruled_out": []
}
```

- Sections are fixed: `baseline` (Validated Baseline), `experiments` (Active Experiments), `ruled_out` (Ruled-Out Approaches). CLI aliases such as `validated-baseline`, `experiment`, and `ruled-out` normalize to these keys.
- `MEMORY.md` is a generated readable mirror of the three sections; `CONTEXT.md` is a generated strict-capped entrypoint (`kind: domain_context`, default 240 / max 250 lines) summarizing baseline, experiments, guardrails, ruled-out approaches, skills, key wiki notes, and storyboards. Both preserve `updated_at` and avoid rewriting unchanged content.

### `SKILL.md` (`pipeline/skills.py`)

- Staged: `domains/<domain>/skills/_staging/<slug>/SKILL.md`; active: `domains/<domain>/skills/<slug>/SKILL.md`; rejected: `domains/<domain>/skills/_rejected/<slug>/SKILL.md`.
- Frontmatter: `name`, `title`, `description`, `domain`, `kind: "skill"`, `status: staged|active|rejected`, `tags`, `sources`, `source_notes`, `schema_version: 1`, `generated_by`, `created_at`, `updated_at`, plus optional `approved_at`, `approved_by`, `rejected_at`, `rejection_reason`.
- Body sections: `## When To Use`, `## Procedure` (numbered steps), `## Related Wiki Notes` (`[[wikilinks]]`), optional `## Guardrails` (related Pitfall notes), `## Sources`, and a review/rejection section. Only human `approve`/`reject` changes lifecycle state; active/rejected slugs are excluded from future staging.
- Cross-tool bridges (`pipeline/bridges.py`) are Markdown bootstrap files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `AGENT_CONTEXT.md`) instructing external tools to read `shared/CONTEXT_INDEX.md`, `domains/<domain>/CONTEXT.md`, and `MEMORY.md` before acting.

## KB publish projection (M5)

`pipeline/kb_publish.py` projects generated atomic wiki notes into the shared KB through an explicit `python -m pipeline kb-publish` run (the hub is never modified or re-rooted):

- Stub: `kb/markdown/03-Resources/auto/<slug>.md` (`type: resource`, `source: eval-storyboard`). Only KB vocabulary frontmatter is emitted: `title`, `type`, `tags`, `created`, `updated`, `source`. Hub-only properties (`kind`, `domain`, `category`, `summary`, `sources`, `storyboards`, `schema_version`, `generated_by`, `updated_at`) are not copied into frontmatter; the summary and `source`/`html`/`processed` pointers are rendered in the body. `domain` becomes a tag next to `generated` and `auto`.
- Rich artefact: referenced storyboards copy to `kb/library/generated/video-summaries/<stem>.html` with `assets/<stem>/` frames; injected hub-local `#wiki-links` backlinks are stripped from the KB copy.
- MOCs and non-generated hub notes are skipped. Publishing is idempotent (unchanged files are not rewritten; `created` is preserved) and refuses to overwrite a target stub lacking `source: eval-storyboard` unless `--force` is given.
- `--reindex` triggers the KB's incremental `hermes-scout` reindex on demand after a publish that changed files (via `kb/agents/scripts/reindex.ps1|sh` or the CLI). The pipeline writes the working tree only; it never commits or pushes.

## Notes

- Serialization is UTF-8 JSON; key order for normalized items follows `NORMALIZED_ITEM_FIELDS`.
- Existing `storyboard.json` v1 remains unchanged for backwards compatibility; consumers can adapt moments with `normalized_item_from_moment`.
- M2 image extraction emits `kind: "image_note"` items; bundle pass 2 consumes pass-1 normalized items and produces a bundle document; M3 wiki synthesis (`pipeline/inbox.py` + `pipeline/wiki.py`) consumes normalized items and bundle documents deterministically and tracks inbox content hashes in `state.json`; M4 context/memory/skills (`pipeline/context.py`, `pipeline/skills.py`, `pipeline/bridges.py`) consume wiki notes/documents and produce `CONTEXT.md`, `MEMORY.md`/`memory.json`, staged/active `SKILL.md`, and cross-tool bridge files.
