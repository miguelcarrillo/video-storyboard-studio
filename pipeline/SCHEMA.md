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

**Video storyboards are one note per video, not one per moment.** A video produces a single generated note with `kind: storyboard_note` under `domains/<domain>/wiki/<Video Title>.md`, whose body mirrors the HTML storyboard text without images: `# <video title>` followed by one `## <card title>` section per moment with its localized category, timestamp, index, summary and sub-points. Its hub frontmatter uses the same wiki fields (`title`, `kind`, `domain`, `category`, `tags`, `summary`, `sources`, `storyboards`, `schema_version`, `generated_by`, `updated_at`). `kb-publish` emits this as one KB resource markdown (`03-Resources/auto/<title-slug>.md`) with the full card body plus the `source`/`html`/`processed` pointers; image/bundle atomic notes keep one note per extracted item. The hub note's `## Sources` storyboard link is hub-local and is stripped from the KB stub.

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

## Categories

The eight canonical English categories, in display order:

`Concept`, `Definition`, `Process/Workflow`, `Instructions`, `Comparison`, `Pitfall`, `Reference/Bibliography`, `Diagram`

`pipeline/schema.py::ALLOWED_CATEGORIES`, `pipeline/render_md.py::CATEGORY_ORDER` and
`CATEGORY_LABELS` are kept in sync with this section by `tests/test_contracts.py`.

## Event vocabulary

`--events-jsonl` is a public stdout contract: one UTF-8 JSON object per line, each with
`event` and ISO-8601 `ts` plus event-specific fields. The canonical set is
`pipeline.events.EVENT_NAMES`; `tests/test_contracts.py` verifies code and docs stay in sync.

| Event | Emitted when |
|---|---|
| `run_started` | A video run begins |
| `prep_started` | Audio/frame extraction starts |
| `prep_reused` | Cached transcript/frames are reused (`--skip-prep`) |
| `transcribe_started` | Whisper transcription starts |
| `prep_completed` | Transcript and candidate frames are ready |
| `single_shot_attempt` | One single-shot OpenCode attempt starts |
| `single_shot_completed` | Single-shot output was parsed and validated |
| `single_shot_failed` | A retryable/repair attempt failed |
| `fallback_to_chunking` | Single-shot failed and time-window chunking starts |
| `chunk_plan` | Chunk window plan was computed |
| `chunk_attempt` | One time-window OpenCode attempt starts |
| `chunk_attempt_failed` | A retryable/repair chunk attempt failed |
| `chunk_completed` | A chunk finished and was cached |
| `chunk_reused` | A chunk was reused from cache |
| `chunk_cache_stale` | A chunk cache fingerprint changed |
| `chunk_cache_invalid` | A cached chunk failed validation and is regenerated |
| `chunk_force_rechunk` | `--force-rechunk` ignored a cached chunk |
| `chunk_skipped` | A time window contained no transcript/frames |
| `artifacts_written` | Storyboard/trajectory/note artifacts were written |
| `run_completed` | A video/image/bundle run finished successfully |
| `run_cancelled` | A run was cancelled |
| `run_failed` | A run failed |
| `image_prepare_started` | Working-copy preparation for one image starts |
| `image_prepare_completed` | Working-copy preparation for one image finishes |
| `image_extraction_attempt` | One image extraction attempt starts |
| `image_extraction_completed` | Image extraction returned normalized items |
| `image_extraction_failed` | A retryable/repair image attempt failed |
| `image_reused` | Cached image extraction was reused |
| `image_cache_stale` | Image cache fingerprint changed |
| `image_cache_invalid` | Cached image result failed validation |
| `image_force_rechunk` | `--force-rechunk` ignored cached image extraction |
| `image_duplicate_skipped` | A near-duplicate image was skipped by pHash |
| `bundle_plan` | Bundle dedupe/plan was computed |
| `bundle_pass1_item_done` | One bundle source finished pass 1 |
| `bundle_pass1_completed` | All pass-1 bundle items finished |
| `bundle_no_items` | Pass 1 produced no items; pass 2 is skipped |
| `bundle_pass2_attempt` | One bundle merge attempt starts |
| `bundle_pass2_completed` | Bundle merge succeeded |
| `bundle_pass2_failed` | A retryable/repair bundle merge attempt failed |
| `bundle_reused` | Cached bundle merge was reused |
| `bundle_cache_stale` | Bundle merge cache fingerprint changed |
| `bundle_cache_invalid` | Cached bundle merge failed validation |
| `bundle_force_rechunk` | `--force-rechunk` ignored cached bundle merge |
| `bundle_unsupported_input` | A bundle contained ignored/non-image inputs |
| `output_renamed` | A previous generated output was renamed or cleaned up |
| `inbox_scan_completed` | Inbox discovery finished |
| `inbox_item_started` | One inbox item started processing |
| `inbox_item_completed` | One inbox item was extracted, written to wiki and archived |
| `inbox_item_skipped` | One inbox item matched its completed content-hash record |
| `inbox_item_planned` | Dry-run planned one inbox item |
| `inbox_item_failed` | One inbox item failed |
| `inbox_domain_routed` | Domain was explicitly/automatically routed |
| `inbox_cancelled` | Inbox run was cancelled |
| `inbox_failed` | Inbox run failed as a whole |
| `inbox_run_completed` | Inbox run summary finished |
| `wiki_note_written` | An atomic wiki note was created/updated |
| `wiki_storyboard_linked` | Storyboard HTML was linked to wiki notes |
| `wiki_synced` | Wikilinks and MOCs were refreshed for a domain |
| `context_synced` | `CONTEXT.md`/`MEMORY.md`/skills were refreshed |
| `job_cancelled` | Service job cancelled |
| `job_completed` | Service job completed |
| `job_failed` | Service job failed |
| `kb_publish_started` | Explicit KB publish run started |
| `kb_note_published` | A KB resource stub was created or updated |
| `kb_note_unchanged` | An existing KB stub matched the hub note |
| `kb_note_conflict` | A foreign stub blocked an overwrite |
| `kb_storyboard_copied` | A storyboard HTML/assets copy was written |
| `kb_storyboard_unchanged` | A storyboard copy matched the source |
| `kb_storyboard_missing` | A referenced hub storyboard did not exist |
| `kb_reindex_started` | On-demand reindex was launched |
| `kb_reindex_completed` | On-demand reindex finished successfully |
| `kb_reindex_skipped` | Reindex skipped (dry-run or no changes) |
| `kb_reindex_failed` | On-demand reindex failed |
| `kb_publish_completed` | Explicit KB publish run finished |

## Local state files

These live under the tool's local hub/work tree (gitignored), never in the vault:

- `state.json` — inbox registry keyed by content hash: `"<kind>:<sha256>"` for files,
  `"<kind>:<tree-sha256>"` for bundle folders (`kind` = `video`/`image`/`bundle`). Each entry
  stores `source_path`, `domain`, `processed_path`, `wiki_notes`, `storyboard`, `run_log`,
  `trajectory_path`, and timestamps. Renaming or moving an input keeps its record; legacy
  path-keyed entries are still read when their `sha256` matches.
- `work/_outputs.json` — generated-output ownership keyed by content hash
  (`image:<file-sha256>`, `bundle:<tree-sha256>`); `output_root` is stored relative to
  `work_root` so moving the project does not orphan the index.
- `work/` layout — kind-namespaced: `work/videos/<stem>/`, `work/images/<stem>/`,
  `work/bundles/<name>/`, `work/_logs/<kind>/<item-slug>/`, `work/_jobs/<job-id>.json` and
  `<job-id>.events.jsonl`. `work/_inbox.lock` is held for the duration of an inbox run
  (exclusive create; a concurrent run fails cleanly with a lock message).
- `events.jsonl` — UTF-8 JSON Lines. Shell redirection on Windows (for example
  `python ... > events.jsonl`) may encode as UTF-16LE; that is a shell artifact, not a
  pipeline output. The pipeline itself always writes UTF-8.

## Notes

- Serialization is UTF-8 JSON; key order for normalized items follows `NORMALIZED_ITEM_FIELDS`.
- `ALLOWED_CATEGORIES` and `render_md.CATEGORY_ORDER` are kept in sync by `tests/test_contracts.py`.
- Existing `storyboard.json` v1 remains unchanged for backwards compatibility; consumers can adapt moments with `normalized_item_from_moment`.
- M2 image extraction emits `kind: "image_note"` items; bundle pass 2 consumes pass-1 normalized items and produces a bundle document; M3 wiki synthesis (`pipeline/inbox.py` + `pipeline/wiki.py`) consumes normalized items and bundle documents deterministically and tracks inbox content hashes in `state.json`; M4 context/memory/skills (`pipeline/context.py`, `pipeline/skills.py`, `pipeline/bridges.py`) consume wiki notes/documents and produce `CONTEXT.md`, `MEMORY.md`/`memory.json`, staged/active `SKILL.md`, and cross-tool bridge files.
