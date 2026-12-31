# Storyboard Generator — User Manual (v1.1)

## 1. Overview & Architecture

The **Storyboard Generator** converts technical videos into clean, non-redundant two-column HTML storyboards **and** converts screenshots / topic screenshot folders into clean, deduplicated Markdown knowledge notes. Structured JSON and audit trajectory logs are written alongside every artifact.

M3 adds an optional **periodic inbox processor and Obsidian-compatible multi-domain wiki**: drop raw captures into `inbox/` (or `inbox/<domain>/`), run `python -m pipeline inbox`, and the existing video/image/bundle extractors feed atomic wiki notes with `[[wikilinks]]`, Map of Content indexes, bidirectional HTML storyboard links, and idempotent content-hash state tracking under `state.json`.

M4 adds **domain context, tiered memory, staged skills with human approval, and cross-tool context bridges**: each domain gets a strictly line-capped `CONTEXT.md` hot entrypoint, `MEMORY.md` + structured `memory.json` (Validated Baseline / Active Experiments / Ruled-Out Approaches), recurring procedural patterns staged as `SKILL.md` candidates under `skills/_staging/` (never auto-activated), and thin `AGENTS.md` / `CLAUDE.md` / `GEMINI.md` adapter templates that tell external AI tools how to load the hub safely.

### Hybrid Pipeline Division of Responsibilities

* **Deterministic Python (`build_storyboard.py` + `pipeline/`):**
  * Extracts mono 16 kHz WAV audio via `ffmpeg`, samples/downsamples frames, and deduplicates near-identical frames using perceptual hashing (`pHash`).
  * Transcribes spoken audio locally via `faster-whisper`.
  * Slices long videos into overlapping time windows when needed, caches each window with a prompt/language/model/input fingerprint, deduplicates boundary moments, validates schema/frame references, and renders final HTML and `trajectory.md` locally.
  * For images: reads EXIF `DateTimeOriginal`/file mtime for `captured_at`, makes downscaled orientation-corrected working copies, dedupes near-identical screenshots with `pHash`, validates normalized `image_note` items, and renders Markdown frontmatter/notes.
  * For image bundles: runs two passes (cached per-image extraction, then coherence merge) with cache fingerprints and deterministic validation of `source_refs`.
  * For the M3 inbox/wiki: discovers supported inbox items, hashes files/bundle trees (SHA-256), skips unchanged completed items via `state.json`, routes explicit domains or auto-classifies unclassified items from `shared/CONTEXT_INDEX.md` keywords, renders atomic Obsidian notes (`domains/<domain>/wiki/`), computes valid reciprocal `[[wikilinks]]`, generates `MOC - <tag>.md` indexes at ≥5 notes, injects storyboard backlinks, and archives completed raw inputs to `processed/` with collision-safe suffixes.
  * For M4 context/memory/skills: maintains structured `memory.json` + readable `MEMORY.md` tiers; renders idempotent, line-capped `CONTEXT.md` hot entrypoints; detects recurring procedural patterns across ≥2 raw sources and drafts staged `SKILL.md` candidates; promotes/rejects skills only through explicit human actions; renders/writes cross-tool bridge templates for OpenCode/Claude/Gemini/generic agents.
* **Agentic Synthesis (`opencode run` + prompts):**
  * `prompts/agent_final.md` (video): filters intros/outros/filler, selects substantive moments, matches frames with `+2s` to `+4s` visual-reveal lag awareness, generalizes titles, writes concise `speech_summary` takeaways with zero visual narration, and merges visual-coupled beats with optional `sub_points`/timestamp ranges.
  * `prompts/screenshot_final.md` (images): extracts a variable-length `items` list (0, 1, or many) into normalized `image_note` items from each image, ignoring UI chrome and avoiding visual narration/OCR dumps. `captured_at`, `source`, `asset`, `language`, and schema fields are filled by Python.
  * `prompts/bundle_final.md` (bundles): merges overlapping pass-1 items across images, orders them logically, keeps unique points, and requires real source filenames in `source_refs`.

### Generated HTML Output

* Light **System Design** design system from `system-design/` with embedded JetBrains Mono font (renders offline).
* Title-first card hierarchy: card title, then compact metadata row (category pill, timestamp/range, card index), then summary and optional bullet sub-points.
* No large overview/description block beneath the page title; `overall_summary` stays in `storyboard.json`.
* **Hide images / Show images** toolbar toggle collapses visuals into a single-column pure-text flow.
* **Print / Save PDF** button with print-specific styles.
* Localized interface and category labels when `--output-language es` is selected.

### Generated Markdown Output (Screenshots & Bundles)

* **Per-image note (`output/<title-slug>.md`)**: YAML frontmatter with `source`, `captured_at`, `category` (primary item category), optional `categories` when an image yields multiple categories, `tags`, `kind: "image_note"`, `schema_version`, `generated_by`. Body: note title, concise summary, optional bullet sub-points (one section per item when multiple items were extracted).
* **Bundle guide (`output/<bundle-title-slug>.md`)**: frontmatter `title`, `sources`, `categories`, `tags`, `kind: "bundle"`, `schema_version`, `generated_by`. Body: title, overview, category sections in logical order (`Concept` → `Definition` → `Process/Workflow` → `Instructions` → `Comparison` → `Pitfall` → `Reference/Bibliography` → `Diagram`), merged items with `*Sources: ...*` lines.
* **Content-based filenames (default `--filename-mode content`)**: image notes and bundle guides are named from the generated title using a lowercase ASCII hyphenated slug (accents stripped), capped by `--slug-max-length` (80). Example: title `Rol del Design Engineer: puente entre diseño y desarrollo` → `output\rol-del-design-engineer-puente-entre-diseno-y-desarrollo.md`. Source identity remains in frontmatter `source`. `--filename-mode source` restores legacy stem filenames (`IMG_8126_cropped.md`). Video HTML always remains `<video-stem>.html`.
* `work\_outputs.json` tracks output filename ownership keyed by content hash (`image:<sha256>` / `bundle:<tree-sha256>`, with `output_root` relative to `work/`), adds deterministic `-2`, `-3` suffixes on title collisions, and protects unindexed existing files in content mode. When a title changes on rerun, a previously generated unmodified file is removed; a user-modified file is left untouched and an `output_renamed` event is logged.
* `--output-language es` localizes prompts, note content, and bundle category headings (frontmatter keys/category enum values remain canonical English).
* M2 bundles are images-only and Markdown-only; HTML bundle output is deferred. Loose top-level images/videos are always processed individually; video files inside bundle subfolders are ignored with a warning.

### Generated Wiki Output (M3 Inbox)

* **Atomic note (`domains/<domain>/wiki/<Note Title>.md`)**: YAML frontmatter `title`, `kind: "wiki_note"`, `domain`, `category`, `tags`, `summary`, `sources`, `storyboards`, `schema_version`, `generated_by`, `updated_at`. Body: title, summary, `## Key Points` bullets, `## Related` valid reciprocal `[[Note Title]]` wikilinks, `## Sources` with `[Open Visual Storyboard](../storyboards/<stem>.html)` (videos) and processed source labels.
* **Map of Content (`domains/<domain>/wiki/MOC - <tag>.md`)**: generated when a topic tag reaches `--moc-min-notes` (default 5) generated notes; frontmatter `kind: "moc"`, `topic`; body lists `[[Note Title]]` links. MOCs are excluded from note counts and related-link scoring.
* **Companion storyboards (`domains/<domain>/storyboards/<stem>.html`)**: videos processed from inbox are rendered with frames copied to `storyboards/assets/<stem>/`; HTML gains a `#wiki-links` section linking back to generated wiki notes.
* **Hidden provenance (`work/_logs/<kind>/<item>/`)**: `trajectory.json`, extraction `events.jsonl`, `run.json` (status/domain/wiki notes/archive path), plus the normal per-item pipeline working files; the Obsidian vault stays clean.
* **Archive (`processed/<domain>/...`)**: completed raw files/folders are moved preserving relative paths; modified reruns preserve older versions with `-<hash8>` suffixes, and byte-identical re-drops are deduplicated. `--no-archive` leaves raw inputs in `inbox/`.
* **Idempotent state (`state.json`)**: keyed by content hash (`<kind>:<sha256>` / `<kind>:<tree-sha256>`) with source paths, resolved domains, produced note titles/storyboards and logs; renames/moves keep the record, unchanged completed items are skipped with zero duplicates, and an exclusive `work/_inbox.lock` rejects concurrent runs. `--force` reprocesses anyway.

### Generated Context, Memory & Skill Output (M4)

* **`domains/<domain>/CONTEXT.md`**: hot entrypoint for external AI tools, strictly capped at `--max-context-lines` (default 240, hard ceiling 250). Sections: Current Baseline, Active Goals & Experiments, Rules & Guardrails (Pitfall wiki links), Ruled-Out Approaches, Active Skills, Staged Skills (explicitly pending/unapproved), Key Wiki Notes (`[[wikilinks]]`), Companion Storyboards, Related Files. If content exceeds the cap it is truncated with a pointer to `wiki/`, `MEMORY.md`, and `skills/`.
* **`domains/<domain>/memory.json`**: canonical structured memory with three lists: `baseline` (Validated Baseline), `experiments` (Active Experiments), `ruled_out` (Ruled-Out Approaches). Each entry has `id`, `title`, `details`, `sources`, `tags`, `auto`, `created_at`, `updated_at`. Auto entries derive from wiki notes carrying matching tags (e.g., `baseline`, `experiment`, `ruled-out`); manual entries come from `python -m pipeline context memory add` or direct JSON edits.
* **`domains/<domain>/MEMORY.md`**: readable mirror of `memory.json` with explicit `## Validated Baseline`, `## Active Experiments`, and `## Ruled-Out Approaches` sections; regenerated idempotently.
* **Staged skills (`domains/<domain>/skills/_staging/<slug>/SKILL.md`)**: modular candidate skills drafted when ≥2 procedural wiki notes (`Process/Workflow` or `Instructions`) from ≥2 distinct raw sources share a topical tag or title token. Includes description, numbered procedure, related wiki links, guardrail pitfalls, sources, and review commands. Nothing is active automatically.
* **Active/rejected skills**: `skills approve` promotes a staged skill to `domains/<domain>/skills/<slug>/SKILL.md` with `status: active`, `approved_by: human`, `approved_at`; `skills reject` moves it to `skills/_rejected/<slug>/SKILL.md` with `status: rejected` and reason. Active and rejected slugs are never re-staged.
* **Bridge templates (`shared/adapters/`)**: `AGENTS.md` (OpenCode/generic coding agents), `CLAUDE.md`, `GEMINI.md`, `AGENT_CONTEXT.md`, and `README.md`. They point tools to `shared/CONTEXT_INDEX.md`, `domains/<domain>/CONTEXT.md`, `MEMORY.md`, wiki links/storyboards, active skills, and `_staging` warnings, with safe rules for proposing/testing alternatives.
* **Inbox integration**: successful inbox passes automatically refresh context/memory/staged skills for existing domains and emit `context_synced` events. Rendering preserves `updated_at` and avoids rewriting unchanged files.

---

## 2. Workspace Directory Layout

```text
video-storyboard-studio/
├── raw_sources/                 # Original downloaded videos (untouched archive)
├── videos/                      # Active input folder processed by build_storyboard.py
├── screenshots/                 # Optional image/bundle input folder (topic subfolders = bundles)
├── inbox/                       # M3 raw landing zone (domain folders or unclassified)
├── processed/                   # M3 archived raw inputs after successful extraction
├── domains/<domain>/            # M3/M4 vault:
│   ├── wiki/                    #   atomic notes + MOCs
│   ├── storyboards/             #   companion HTML + assets/<stem>/
│   ├── CONTEXT.md               #   hot AI entrypoint (capped)
│   ├── MEMORY.md                #   readable memory tiers
│   ├── memory.json              #   canonical structured memory
│   └── skills/                  #   active/<slug>/SKILL.md, _staging/, _rejected/
├── shared/CONTEXT_INDEX.md      # M3 domain routing map
├── shared/adapters/             # M4 AGENTS.md, CLAUDE.md, GEMINI.md, AGENT_CONTEXT.md
├── state.json                   # M3 idempotent inbox content-hash registry
├── excluded/                    # Files listed here are logged as ignored in trajectory
├── prompts/
│   ├── agent_final.md           # Video storyboard prompt
│   ├── screenshot_final.md      # Screenshot/image note pass-1 prompt
│   └── bundle_final.md          # Bundle pass-2 merge prompt
├── system-design/               # Design tokens, embedded font, component kit
├── pipeline/                    # Headless core:
│   ├── video.py / cli.py / config.py              # Video core, CLI orchestration, PipelineConfig
│   ├── events.py / errors.py / opencode.py        # Events/EVENT_NAMES, error taxonomy, Popen runner
│   ├── parallel.py / workspace.py                 # Bounded workers, kind-namespaced work dirs
│   ├── service.py / schema.py / images.py / bundle.py
│   ├── naming.py / render_md.py / prompts.py / kb_publish.py
│   ├── inbox.py + inbox_cli.py / wiki.py          # M3 inbox + wiki
│   ├── context.py + context_cli.py / skills.py / bridges.py  # M4 context/memory/skills/bridges
│   └── tui.py + __main__.py     # Textual TUI + `python -m pipeline` dispatcher
├── work/
│   ├── videos/<video_stem>/     # Video artifacts (audio, transcript, frames, chunks, storyboard, trajectory)
│   ├── images/<image_stem>/     # Standalone image: items/<slug>/, items.json, trajectory.json/.md
│   ├── bundles/<bundle_name>/   # Bundle: items/<slug>/, items_pass1.json, bundle.json, bundle_result.json, bundle_meta.json, trajectory.json/.md
│   ├── _logs/<kind>/<item>/     # Run/dedupe logs; M3 inbox provenance
│   ├── _jobs/                   # Service-layer job state (json) + event history (events.jsonl)
│   └── _inbox.lock              # Exclusive lock while an inbox run is active
├── work/_outputs.json           # Content-hash keyed output filename ownership/hash index
├── output/
│   ├── <video_stem>.html        # Final clean two-column interactive storyboard (source-stem named)
│   ├── <title-slug>.md          # Clean per-image note (or <image_stem>.md with --filename-mode source)
│   └── <bundle-title-slug>.md   # Clean merged bundle guide (or <subfolder-name>.md with source mode)
├── build_storyboard.py          # Thin backwards-compatible CLI shim (core in pipeline/)
├── serve_opencode.ps1           # Helper to run persistent local OpenCode server
├── grade_helper.py              # Evaluation grading CLI helper
├── prep_inputs.py               # Shared preprocessing utility (audio/frames/transcript)
├── tests/                       # Offline unit/integration tests
├── pipeline/SCHEMA.md           # Normalized item, bundle, wiki, job/state, event & category contracts
└── requirements.txt             # Python dependencies
```

---

## 3. Prerequisites & Environment Setup (Windows PowerShell)

1. **System & Python dependencies:** `ffmpeg` on `PATH`, `opencode` CLI on `PATH`, Python 3.10+ (tested with Python 3.14), and the packages in `requirements.txt`.
2. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
   If PowerShell blocks activation: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
3. **Optional Persistent Server (`serve_opencode.ps1`):**
   Running `opencode serve` in a secondary terminal avoids cold-start overhead on every video or time-window chunk.
   ```powershell
   # Terminal 2: Start local OpenCode server
   .\serve_opencode.ps1 -Port 4096
   ```
4. **Server Authentication:**
   When using `--attach http://127.0.0.1:4096`, set `OPENCODE_PASSWORD` in the terminal running `build_storyboard.py`:
   ```powershell
   $env:OPENCODE_PASSWORD = "your-server-password"
   # Optional if username differs from default "opencode":
   # $env:OPENCODE_SERVER_USERNAME = "opencode"
   ```

---

## 4. Scenario Workflows

### Scenario A: Standard Full Run (Short-to-Medium Videos, < 15 Minutes)

A standard run automatically handles **both preprocessing** (`ffmpeg` + `pHash` + `faster-whisper`) **and agent synthesis** in a single command.

1. **Move or copy videos from `raw_sources\` to `videos\` (without cropping/re-encoding):**
   ```powershell
   New-Item -ItemType Directory -Force -Path .\videos, .\excluded, .\work, .\output | Out-Null

   # Copy only video files while keeping originals in raw_sources
   Get-ChildItem -Path .\raw_sources -File |
     Where-Object { $_.Extension -in '.mp4', '.mkv', '.mov', '.webm', '.avi' } |
     Copy-Item -Destination .\videos
   ```
2. **Run `build_storyboard.py`:**
   ```powershell
   # With persistent server:
   python build_storyboard.py `
     --prompt-file prompts\agent_final.md `
     --sample-fps 1.0 `
     --hash-threshold 5 `
     --attach "http://127.0.0.1:4096"

   # Without server (spawns local opencode run per request):
   python build_storyboard.py `
     --prompt-file prompts\agent_final.md `
     --sample-fps 1.0 `
     --hash-threshold 5
   ```
3. **Open the generated HTML storyboard:**
   ```powershell
   Get-ChildItem .\output\*.html | ForEach-Object { Start-Process $_.FullName }
   ```

### Scenario B: Preprocessing Videos Before Running (Trimming / Cropping / Custom Input Folder)

If you want to trim a long recording down to a specific segment or isolate specific clips before running the pipeline:

1. **Trim a segment with `ffmpeg` (`-c copy` for fast lossless trim, or re-encode if exact keyframe accuracy is needed):**
   ```powershell
   # Fast stream-copy trim from 00:02:00 for 10 minutes (600s)
   ffmpeg -ss 00:02:00 -i ".\raw_sources\Full Lecture.mp4" -t 600 -c copy ".\videos\Lecture_Part1.mp4"
   ```
2. **Isolate a specific batch folder using `--videos-dir`:**
   Instead of moving files in and out of `.\videos\`, point `--videos-dir` directly at any folder:
   ```powershell
   python build_storyboard.py `
     --videos-dir .\videos_batch_test `
     --prompt-file prompts\agent_final.md `
     --attach "http://127.0.0.1:4096"
   ```

### Scenario C: Long Videos (~20–60+ Minutes) with Time-Window Chunking

Long videos generate hundreds of candidate frames and multi-page transcripts that can overflow single-shot context or truncate JSON output. `build_storyboard.py` handles this via **overlapping time-window chunking**:

* **Automatic mode (`--chunk-mode auto`, default):** Any video at or above `--chunk-threshold-seconds` (`900s` = 15 min) automatically splits into overlapping windows (`600s` chunks with `20s` overlap), caches each chunk under `work\<stem>\chunks\`, deduplicates boundary moments, and stitches a unified storyboard.
* **Tuning sampling for long videos:** Lower `--sample-fps` to `0.5` (or `0.33` for slide-heavy talks), raise `--hash-threshold` to `7`–`8` to filter minor frame jitter, and cap `--max-width` at `1024` to keep frame payload lean.

```powershell
$env:OPENCODE_PASSWORD = "your-server-password"   # if required by your server
python build_storyboard.py `
  --videos-dir .\videos_40m `
  --prompt-file prompts\agent_final.md `
  --sample-fps 0.5 `
  --hash-threshold 7 `
  --max-width 1024 `
  --chunk-mode on `
  --chunk-seconds 600 `
  --chunk-overlap-seconds 20 `
  --output-language es `
  --attach "http://127.0.0.1:4096"
```

> **Resuming and cache invalidation:** Completed chunks are saved as `work\<stem>\chunks\chunk_XX_....json` with a matching `.meta.json` fingerprint. Re-running the same command reuses only matching chunks and resumes interrupted runs. If you change the prompt, `--output-language`, model, window settings, transcript, or frames, stale chunks are detected automatically and regenerated. Use `--force-rechunk` to ignore all cached chunks explicitly.

### Scenario D: Fast Prompt or Model Iteration (`--skip-prep`)

Once `transcript.json` and `candidate_frames.json` exist in `work\<stem>\`, pass `--skip-prep` to bypass `ffmpeg` and `faster-whisper` and re-run synthesis + HTML rendering only:

```powershell
python build_storyboard.py `
  --prompt-file prompts\agent_final.md `
  --output-language es `
  --skip-prep `
  --attach "http://127.0.0.1:4096"
```

Chunk fingerprints make stale cached chunks regenerate automatically after prompt/language/model edits. Use `--force-rechunk` when you want to ignore valid cached chunks anyway.

### Scenario E: Auditing & Evaluating Output Quality (`grade_helper.py`)

To evaluate extracted moments against the transcript and trajectory logs:

```powershell
# Wrap folder names containing spaces in double quotes
python grade_helper.py --video-stem "GraphQL Explained in 100 Seconds" --run 2
```

The grader displays each card's timestamp/range, category, title, summary, sub-points, frame, and selection rationale.

### Scenario F: Running Tests Offline

The offline test suite needs no ffmpeg, Whisper model, or OpenCode server (includes Textual headless pilot tests):

```powershell
python -m unittest discover -v
```

### Scenario F2: Textual TUI v0.1 (`python -m pipeline tui`)

For point-and-click/local terminal operation, launch the Textual TUI from an activated venv (or use `.\.venv\Scripts\python.exe -m pipeline tui`):

```powershell
python -m pipeline tui
```

Tabs:
- **Run** — choose `Video storyboard`, `Single image note`, or `Image bundle folder`, enter the input path, and click **Add to Queue**. Jobs are processed sequentially on a background worker, using the Settings tab's values.
- **Jobs** — live queue table (Job ID, Type, Source, Status, Progress, Output), active-job progress bar, **Cancel Active Job** (sets the job's `cancel_event`; completed chunks/images/passes remain cached for resume), **Open Selected Output**, and **Refresh Jobs** (reloads persisted `work\_jobs\*.json` history).
- **Events** — live structured event log for queued/active jobs; **Clear Event Log**.
- **Outputs** — HTML/Markdown files under the current output directory; **Refresh Outputs** and **Open Selected Output** (opens with the OS default app).
- **Inbox** — **Scan Inbox** lists discovered inbox items with routing guess, new/modified/unchanged status and SHA-256 prefix; **Process Inbox** queues an inbox pass on the shared sequential worker (progress + live events + cancellation via **Cancel Active Job**); **Open Hub** opens the hub root.
- **Wiki** — domain-filtered table of wiki notes + MOC indexes, raw Markdown preview, **Refresh Wiki**, and **Open Selected Note**.
- **Context** — domain selector + **CONTEXT.md / MEMORY.md** toggle, **Sync Context** (rebuild memory/context/skills), raw preview, and **Open Selected Doc**.
- **Skills** — staged/active/rejected skills table, `SKILL.md` preview, **Approve / Promote**, **Reject**, **Open SKILL.md**, and **Refresh Skills**.
- **Settings** — mirrors the CLI flags: work/output/excluded dirs; video/image/bundle prompt files; output language; model override; OpenCode server URL; max width; pHash threshold; max retries; force rechunk; filename mode + slug max length; knowledge hub root; inbox/processed/domains/shared/state paths; fallback domain; MOC threshold; archive/force switches; CONTEXT.md line cap; Whisper model/device; sample FPS; chunk mode/threshold/seconds/overlap; skip prep. **Apply & Refresh Tables** reloads job/output/inbox/wiki/context/skills tables from the configured directories.

Notes:
- The TUI only builds `VideoJobRequest` / `ImageJobRequest` / `BundleJobRequest` / `InboxRequest` objects and calls the service/inbox/context/skills layer with `quiet=True` (so pipeline log lines never corrupt the Textual screen). Job state and event streams are persisted in `work\_jobs\<job_id>.json` and `.events.jsonl`; inbox provenance lives in `work\_logs\<item>\`; context/skills state lives under `domains\<domain>\`.
- `Ctrl+Q` quits. If the app closes while a job is active, its `cancel_event` is set; caches make the next run resumable.
- Inbox processing can also be run headlessly via `python -m pipeline inbox` (suitable for Windows Task Scheduler); context/memory/skills/bridges have the headless `python -m pipeline context` CLI.

### Scenario G: Screenshot / Image Notes (Per-File Mode)

Input folder with images (top-level loose images and images inside subfolders processed individually in `per-file` mode). Output names default to generated-title slugs; nested placeholder/fallback names use flattened source names like `folder__image.md` only when `--filename-mode source` or the title is empty:

```powershell
python build_storyboard.py `
  --inputs-dir .\screenshots `
  --input-type image `
  --output-language en `
  --hash-threshold 5 `
  --max-width 1280 `
  --attach "http://127.0.0.1:4096"
```

Behavior:
- pHash dedupe drops accidental duplicate screenshots before extraction (dedupe log at `work\_logs\image_dedupe.json` when duplicates exist).
- Each image gets a working copy `work\<image_stem>\items\<slug>\image.jpg` (orientation-corrected, downscaled to `--max-width`), normalized items (`result.json`), cache metadata (`meta.json`), raw attempts, `work\<image_stem>\items.json`, `work\<image_stem>\trajectory.json|md`, and an output Markdown note named from `note_title` by default (e.g., `output\rol-del-design-engineer-puente-entre-diseno-y-desarrollo.md`).
- EXIF `DateTimeOriginal`/file mtime becomes frontmatter `captured_at`; `source` is the relative filename in `--inputs-dir`.
- Add `--filename-mode source` to use `output\<image_stem>.md` instead, or `--slug-max-length N` to cap content slugs. `work\_outputs.json` records source→filename ownership; `trajectory.json` records `output_file`, `output_slug`, and `filename_mode`.
- Image output is Markdown only in M2. `--skip-prep` applies to video prep only; image pass-1 caches are always reused when fingerprints match.

### Scenario H: Topic Folder Bundles (`--batch-mode bundle`)

Folder layout:

```text
screenshots/
├── loose-shot.png          # loose top-level image -> own note: output\<note-title-slug>.md
├── topic-a/                # immediate subfolder -> bundle: output\<bundle-title-slug>.md
│   ├── 01.png
│   ├── 02.png
│   └── nested/03.png       # collected recursively into topic-a
└── topic-b/                # bundle: output\<bundle-title-slug>.md
    └── ...
```

Run:

```powershell
python build_storyboard.py `
  --inputs-dir .\screenshots `
  --input-type image `
  --batch-mode bundle `
  --hash-threshold 5 `
  --output-language es `
  --attach "http://127.0.0.1:4096"
```

Two-pass behavior:
1. **Pass 1** extracts cached normalized items per image inside each bundle subfolder (same `work\<bundle>\items\<slug>\` cache as standalone mode). Duplicate images via pHash are skipped and recorded in `trajectory.json` and events; loose top-level images are not merged into bundles and remain individual notes.
2. **Pass 2** sends pass-1 items to `prompts\bundle_final.md` to merge overlaps, drop redundancy, order items logically, and validate every `source_refs` entry against real source filenames (unknown refs trigger a repair retry). Results are cached in `work\<bundle>\bundle_result.json` + `bundle_meta.json` (fingerprint includes bundle prompt hash, language, model, pass-1 items, sources, bundle name).
3. Output: `output\<bundle-title-slug>.md` by default (generated from the merged guide `title`; `--filename-mode source` uses `<bundle-name>.md`); canonical merged JSON in `work\<bundle>\bundle.json`, pass-1 aggregate in `items_pass1.json`, and audit logs in `trajectory.json|md`.
4. **M2 scope:** image bundles only. Video files inside bundle subfolders are ignored with a logged warning; loose top-level videos still use the existing storyboard pipeline. HTML bundle output is deferred.
5. Content filename collisions get `-2`, `-3` suffixes through `work\_outputs.json`; rerunning after a title change removes the previous generated file if unmodified and keeps/logs it if you edited it.

### Scenario I: Periodic Inbox Processor & Obsidian Wiki (`python -m pipeline inbox`)

Scaffold a knowledge hub (defaults to the current directory as hub root):

```powershell
python -m pipeline inbox --init
# Optionally seed CONTEXT_INDEX.md with chosen domains:
python -m pipeline inbox --init --domain backend-development --domain video-production
```

Drop raw captures into the inbox:

```text
inbox/
├── backend-development/
│   ├── api-talk.mp4             # explicit domain -> video storyboard + wiki notes
│   ├── screenshot.png           # explicit domain -> image extraction -> wiki notes
│   └── fastapi-topic/           # immediate folder with images -> bundle merge -> wiki notes
└── unclassified/
    └── fastapi-overview.png     # auto-classified using shared/CONTEXT_INDEX.md keywords
```

Preview and run:

```powershell
python -m pipeline inbox --dry-run
python -m pipeline inbox --attach "http://127.0.0.1:4096"
# Scheduled/forced variants:
python -m pipeline inbox --force --output-language es
python -m pipeline inbox --no-archive
```

What happens:
1. **Discovery + hashing** — Supported videos/images and image-bundle folders are discovered; files use SHA-256 and bundle folders use a deterministic tree hash. `state.json` skips completed items with an unchanged hash, and reprocesses new or modified items in place (no duplicate wiki notes).
2. **Domain routing** — `inbox/<domain>/...` routes explicitly. Loose `inbox/` files and `inbox/unclassified/...` are scored against domain names/descriptions/keywords in `shared/CONTEXT_INDEX.md` (filename/explicit path first, then extracted titles, summaries and tags); unmatched items fall back to `--default-domain` (`unclassified` by default).
3. **Extraction** — Videos reuse the full storyboard pipeline (ffmpeg/Whisper/chunking/OpenCode); images reuse per-image vision extraction; folders reuse two-pass bundle synthesis. All artifacts live under hidden provenance `work\_logs\<kind>\<item>\` (`trajectory.json`, extraction `events.jsonl`, `run.json`, staging output/work files).
4. **Wiki synthesis** — Each extracted takeaway becomes/updates an atomic note `domains\<domain>\wiki\<Note Title>.md` (sanitized title used as filename so `[[wikilinks]]` resolve without aliases). Same-title updates union tags/key points/sources/storyboards; colliding user-authored notes are preserved and generated notes receive a numbered title like `Title (2)`.
5. **Linking + MOC** — Generated notes in the same domain are scored by shared tags and title tokens; valid reciprocal links appear under `## Related`. When a tag appears on at least `--moc-min-notes` (5) generated notes, `MOC - <tag>.md` indexes them (excluded from note counts and related links). User notes remain valid link targets and are never rewritten.
6. **Companion storyboards** — Videos render to `domains\<domain>\storyboards\<stem>.html` with frames under `storyboards\assets\<stem>\`; wiki notes link `[Open Visual Storyboard](../storyboards/<stem>.html)` and the HTML gets a `#wiki-links` backlink section.
7. **Archive + state** — Completed raw inputs move to `processed\<domain>\...` (relative paths preserved; collisions get `-<hash8>` suffixes; identical re-drops are removed only when the archived copy matches byte-for-byte). State records hashes, source/processed paths, domain/routing, note titles, storyboard and log paths.
8. **Events** — Add `--events-jsonl` for `inbox_scan_completed`, `inbox_item_started`/`inbox_item_completed`/`inbox_item_skipped`/`inbox_item_planned`/`inbox_item_failed`, `inbox_domain_routed`, `wiki_note_written`, `wiki_storyboard_linked`, `wiki_synced`, `inbox_run_completed`, `inbox_cancelled`, plus wrapped extraction events tagged with `item`. The CLI exits non-zero if any item failed.

Example scheduled task (Windows PowerShell; adjust activation/venv and server URL):

```powershell
schtasks /Create /TN "StoryboardInbox" /SC HOUR 1 /F /TR "powershell -NoProfile -Command `"cd 'C:\path\to\video-storyboard-studio'; & '.\.venv\Scripts\python.exe' -m pipeline inbox --attach 'http://127.0.0.1:4096'`""
```

Inbox CLI reference (`python -m pipeline inbox`):
- `--root` (default `.`), `--inbox-dir` (`inbox`), `--processed-dir` (`processed`), `--domains-dir` (`domains`), `--shared-dir` (`shared`), `--work-dir` (`work`), `--state-file` (`state.json`); relative paths resolve under `--root` (absolute paths are used as-is).
- `--init`, `--domain` (repeatable for starter index), `--dry-run`, `--force`, `--no-archive`, `--moc-min-notes` (5), `--default-domain` (`unclassified`).
- Extraction flags mirror the main CLI: `--prompt-file`, `--image-prompt-file`, `--bundle-prompt-file`, `--excluded-dir`, `--output-language`, `--model`, `--attach`, `--whisper-model`, `--device`, `--sample-fps`, `--hash-threshold`, `--max-width`, `--skip-prep`, `--chunk-mode`, `--chunk-threshold-seconds`, `--chunk-seconds`, `--chunk-overlap-seconds`, `--max-retries`, `--max-workers`, `--force-rechunk`, `--filename-mode`, `--slug-max-length`, `--quiet`, `--events-jsonl`.

### Scenario J: Domain Context, Memory, Skills & Cross-Tool Bridges (`python -m pipeline context`)

M4 grounds external AI tools in each domain's baseline, experiments, ruled-out approaches, linked wiki notes, and approved skills.

Scaffold/re-sync:
```powershell
# Init hub + shared/adapters templates + refresh context for a domain
python -m pipeline context init --root . --domain backend-development

# Rebuild memory/skills/MEMORY.md/CONTEXT.md for all or selected domains (default line cap 240, hard max 250)
python -m pipeline context sync
python -m pipeline context sync --domain backend-development --max-context-lines 200
```

Manage explicit memory tiers:
```powershell
# Validated baseline
python -m pipeline context memory add --root . --domain backend-development --section baseline `
  --title "Use FastAPI" --details "Primary API framework." `
  --source "processed/backend-development/api.mp4" --tag python

# Active experiment (also accepts --section experiments / experiment)
python -m pipeline context memory add --domain backend-development --section experiments `
  --title "Trial Redis Cache" --details "Measuring hit rate." --source "processed/backend-development/cache.png"

# Ruled-out approach (also accepts --section ruled-out / ruled_out / rejected)
python -m pipeline context memory add --domain backend-development --section ruled-out `
  --title "SQLite For Production" --details "Lock contention under writes." --source "processed/backend-development/sqlite.png"

python -m pipeline context memory list --domain backend-development
python -m pipeline context memory list --domain backend-development --json
python -m pipeline context memory remove --domain backend-development --section baseline --entry "Use FastAPI"
```

Review staged skills:
```powershell
python -m pipeline context skills list
python -m pipeline context skills list --domain backend-development --json
python -m pipeline context skills sync --domain backend-development
python -m pipeline context skills approve --domain backend-development --slug deployment
python -m pipeline context skills reject --domain backend-development --slug debugging --reason "Too noisy"
```

Generate cross-tool bridges:
```powershell
# Thin templates under shared/adapters/: AGENTS.md, CLAUDE.md, GEMINI.md, AGENT_CONTEXT.md, README.md
python -m pipeline context bridges

# Concrete bridge for a domain/project:
python -m pipeline context bridge --target claude --domain backend-development --root . --output .\CLAUDE.md
python -m pipeline context bridge --target opencode --domain backend-development --root . --output .\AGENTS.md
python -m pipeline context bridge --target gemini --domain backend-development --root . --output .\GEMINI.md
```

Behavior:
1. **Memory tiers** — `memory.json` stores entries in `baseline`, `experiments`, and `ruled_out` with id, title, details, sources, tags, timestamps, `auto` flag. `MEMORY.md` mirrors the three sections. `add` updates existing same-title entries (merges sources/tags, replaces non-empty details) and is idempotent when nothing changes.
2. **Auto memory from wiki tags** — notes tagged `baseline`/`validated`/`standard`/`decision`/`stack`/`architecture`/`best-practice`/`recommended`/`adopt` become Validated Baseline entries; `experiment`/`experimental`/`active-experiment`/`poc`/`prototype`/`trial`/`spike` become Active Experiments; `ruled-out`/`rejected`/`avoid`/`anti-pattern`/`deprecated`/`do-not-use` become Ruled-Out Approaches. Auto entries update/move when note tags change and are marked `*(auto)*` in `MEMORY.md`; manual entries are untouched.
3. **`CONTEXT.md` hot entrypoint** — includes Current Baseline, Active Goals & Experiments, Rules & Guardrails (Pitfall wiki links), Ruled-Out Approaches, Active Skills, Staged Skills (explicitly pending approval), Key Wiki Notes (`[[wikilinks]]`), Companion Storyboards (relative links), Related Files. Strictly capped at `--max-context-lines` (default 240, ceiling 250); unchanged content keeps `updated_at` and is not rewritten.
4. **Skill drafting** — notes in `Process/Workflow` or `Instructions` sharing a non-generic tag or title token across ≥2 distinct raw capture sources produce a modular candidate at `domains\<domain>\skills\_staging\<slug>\SKILL.md` with numbered procedure, related wiki links, guardrail pitfalls, sources, and review commands. Staging is idempotent and updates in place if notes change.
5. **Human approval gate** — `skills approve` moves stage → `skills\<slug>\SKILL.md` (active; frontmatter `status: active`, `approved_by: human`, `approved_at`; body no longer marked pending); `skills reject` moves stage → `skills\_rejected\<slug>\SKILL.md` (`status: rejected`, reason). Active/rejected slugs are not re-staged. Context/skills files refresh after approve/reject.
6. **Inbox integration** — each successful `python -m pipeline inbox` run calls context sync for existing domains and emits `context_synced` events; `python -m pipeline inbox --init` also writes bridge templates.
7. **Bridges** — templates instruct tools to read `shared\CONTEXT_INDEX.md`, confirm the active domain, read `CONTEXT.md` then `MEMORY.md`, follow `[[wikilinks]]`/storyboards, treat `_staging` skills as unapproved, consult Ruled-Out Approaches before proposing alternatives, frame alternatives as experiments, and record settled decisions with `context memory add`.

---

## 5. CLI Reference (`build_storyboard.py`)

| Flag | Default | Purpose |
| :--- | :--- | :--- |
| `--inputs-dir` / `--videos-dir` | `videos` | Directory containing input videos and/or images |
| `--input-type` | `auto` | Input kind: `auto` (detect from extensions), `video`, or `image` |
| `--batch-mode` | `per-file` | `per-file`: every image processed individually (recursive). `bundle`: each immediate subfolder is one image bundle; loose top-level files stay individual |
| `--output-format` | `auto` | `auto` (video → HTML, image/bundle → Markdown) or `md` (image/bundle only in M2) |
| `--filename-mode` | `content` | Image/bundle output filenames: `content` (generated-title slug) or `source` (original stem). Video HTML always stays source-stem named |
| `--slug-max-length` | `80` | Maximum length for content-based output filename slugs |
| `--excluded-dir` | `excluded` | Directory of ignored files recorded in video trajectory logs |
| `--work-dir` | `work` | Working directory for audio, frames, transcripts, chunks, image/bundle caches, JSONs |
| `--output-dir` | `output` | Output directory for rendered `.html` storyboards and `.md` notes/bundles |
| `--prompt-file` | `prompts/agent_final.md` | Video storyboard prompt instruction file |
| `--image-prompt-file` | `prompts/screenshot_final.md` | Screenshot/image extraction prompt (bundle pass 1 too) |
| `--bundle-prompt-file` | `prompts/bundle_final.md` | Bundle pass-2 coherence/merge prompt |
| `--whisper-model` | `base` | `faster-whisper` model size (`tiny`, `base`, `small`, `medium`, `large-v3`) |
| `--device` | `cpu` | Inference device for Whisper (`cpu` or `cuda`) |
| `--sample-fps` | `1.0` | Frame extraction rate before `pHash` deduplication |
| `--hash-threshold` | `5` | Minimum perceptual hash Hamming distance (`0–64`) to keep a frame |
| `--max-width` | `1280` | Max pixel width for extracted candidate JPGs |
| `--chunk-mode` | `auto` | Time-window chunking mode: `auto`, `on`, or `off` |
| `--chunk-threshold-seconds` | `900.0` | Duration threshold (`15 min`) triggering `auto` chunking |
| `--chunk-seconds` | `600.0` | Window size (`10 min`) per chunk |
| `--chunk-overlap-seconds` | `20.0` | Overlap between consecutive windows to catch boundary concepts |
| `--output-language` / `--language` | `en` | Output language for storyboard text and HTML labels: `en` or `es` |
| `--max-retries` | `2` | Retries after retryable OpenCode failures or model validation errors (programming errors are not retried) |
| `--max-workers` | `4` | Bounded worker pool for loose images, bundle pass 1 and time-window chunks |
| `--force-rechunk` | `False` | Ignore cached video chunks, image pass-1 results, and bundle pass-2 results |
| `--model` | `None` | Optional OpenCode model override |
| `--attach` / `--server` | `None` | URL of running `opencode serve` instance (e.g., `http://127.0.0.1:4096`) |
| `--skip-prep` | `False` | Reuse existing `transcript.json` and `candidate_frames.json` (video only) |
| `--events-jsonl` | `False` | Emit structured progress events as JSON lines on stdout (human logs suppressed) |

---

## 5b. Headless Core, Job Service & Structured Events

For UI integrations (Textual TUI, local web UI, inbox automation), the same pipeline is available without parsing human log text:

* **`--events-jsonl`** prints one UTF-8 JSON object per line on stdout with `event`, `ts`, and payload fields such as `kind`, `video_file`/`source`/`bundle`, `chunk`, `attempt`, `items`, `moments`, `html_path`/`md_path`, `error`. The canonical event vocabulary is `pipeline/events.py::EVENT_NAMES`, fully documented in the Event vocabulary table in `pipeline/SCHEMA.md` and checked by `tests/test_contracts.py`. (A Windows shell redirect `> events.jsonl` may create a UTF-16LE file; that is a shell artifact — the pipeline itself writes UTF-8 JSONL.)
* **`pipeline/service.py`** exposes `VideoJobRequest`, `ImageJobRequest`, `BundleJobRequest` (with `from_config` sharing `PipelineConfig`), `run_job`, `run_image_job`, `run_bundle_job`, `list_inputs`, `list_bundle_dirs`, `list_prepared_work`, `load_job_state`, `list_jobs`, `job_events`, and `cancel_event` support (threading.Event; checked between chunks/images/passes and kills an active OpenCode subprocess; completed caches remain resumable). Job state is stored in `work/_jobs/<job_id>.json` and event history in `work/_jobs/<job_id>.events.jsonl`. Returned results include `job_id` and output paths (`html_path` or `md_path`, `bundle_json_path`, `trajectory_path`). Service runners accept `quiet=True` to suppress human/JSONL stdout while still delivering events to `emit` callbacks (used by the TUI).
* **`pipeline/schema.py`** defines the versioned normalized item contract shared by video moments and `image_note` items (`kind`, `source`, `summary`, `sub_points`, `timestamp`, `seconds`, `captured_at`, `asset`, `language`, `tags`, ...) plus the bundle document contract (`BUNDLE_ITEM_FIELDS`/`BUNDLE_DOCUMENT_FIELDS`). See `pipeline/SCHEMA.md`.
* **`pipeline/inbox.py` + `pipeline/inbox_cli.py`** expose `InboxRequest`, `process_inbox(request, emit=..., cancel_event=...)`, `discover_inbox_items`, `classify_domain`, `load_context_index`, `load_state`/`save_state`, `init_hub`, and `move_to_archive`. Events include inbox item lifecycle, routing, wiki writes, sync, completion and failure; `cancel_event` is checked between items and forwarded into extraction pipelines. `python -m pipeline inbox` is the scheduler-friendly CLI.
* **`pipeline/wiki.py`** exposes `WikiStore` (`upsert_note`, `rebuild_links`, `update_mocs`, `sync`, `list_notes`, `list_all_notes`), `parse_wiki_note`, `render_wiki_note`/`render_moc_note`, and `inject_storyboard_wiki_links`. It is deterministic/local so wiki updates are idempotent and versionable.
* **`pipeline/context.py` + `pipeline/context_cli.py`** expose `load_memory`, `save_memory`, `add_memory_entry`, `remove_memory_entry`, `sync_memory_from_wiki`, `render_context_markdown`, `render_memory_markdown`, `sync_domain_context`, and `sync_domains`. `python -m pipeline context` provides `init`, `sync`, `memory add/list/remove`, `skills list/sync/approve/reject`, `bridge`, `bridges`.
* **`pipeline/skills.py`** exposes `detect_skill_candidates`, `sync_skills`, `list_skills`, `parse_skill`, `promote_skill` (approve), `reject_skill`, and skill path helpers. Active skills live at `domains/<domain>/skills/<slug>/SKILL.md`; staged/rejected live under `_staging/` and `_rejected/`.
* **`pipeline/bridges.py`** exposes `render_bridge(target, domain=..., hub_root=...)`, `write_bridge`, `write_bridge_templates`, and `BRIDGE_TARGETS` (`opencode`, `claude`, `gemini`, `generic`).

---

## 6. Troubleshooting Quick Reference

* **`ModuleNotFoundError: No module named 'imagehash'`:** You launched the script with a Python that is not the project virtual environment. Use `.\.venv\Scripts\python.exe build_storyboard.py ...` or activate `.venv` first.
* **`FileNotFoundError` in `grade_helper.py`:** Video work dirs live at `work\videos\<stem>` (legacy `work\<stem>` caches are reused). Check folder names via `Get-ChildItem .\work\videos -Directory | Select-Object -ExpandProperty Name` and pass `--video-stem` in quotes.
* **`UnauthorizedError: Authentication required` with `--attach`:** Export `$env:OPENCODE_PASSWORD` in the same PowerShell session before running `build_storyboard.py`, or omit `--attach` to run standalone.
* **Too many or too few candidate frames:** Inspect `work\<stem>\candidate_frames.json`. Increase `--hash-threshold` (e.g., `7`–`9`) or lower `--sample-fps` (e.g., `0.5`) if near-duplicate frames flood the folder; lower `--hash-threshold` (`3`–`4`) if fast slide transitions are missed.
* **Chunk cache confusion:** Check `work\<stem>\chunks\*.meta.json` for the fingerprint, language, model, and window each chunk was generated with. Use `--force-rechunk` to rebuild from scratch.
* **Image extraction / bundle cache confusion:** Per-image caches live in `work\images\<stem>\items\<slug>\meta.json` or `work\bundles\<bundle>\items\<slug>\meta.json`; bundle pass-2 cache lives in `work\bundles\<bundle>\bundle_meta.json`. Legacy flat cache dirs are reused automatically. Fingerprints cover prompt, language, model, image bytes, `--max-width` (images), and bundle pass-1 items/sources (pass 2). Use `--force-rechunk` to ignore matching caches.
* **Output filename looks wrong / old filename remains:** Default `--filename-mode content` names `.md` outputs from generated titles; pass `--filename-mode source` for legacy stems (`IMG_8126_cropped.md`). Title collisions add `-2`, `-3` via `work\_outputs.json`. If a title changes, an unmodified old generated file is removed; if you edited it, it is left in place with an `output_renamed` event (`kept_modified_previous: true`). Video HTML output is unchanged (source stem).
* **`Missing image prompt file` or `Missing bundle prompt file`:** Image/bundle extraction uses `--image-prompt-file` (`prompts\screenshot_final.md`) and `--bundle-prompt-file` (`prompts\bundle_final.md`) — separate from the video `--prompt-file` (`prompts\agent_final.md`).
* **Bundle warnings about video files:** M2 bundles are images-only. Video files inside bundle subfolders are skipped with an `bundle_unsupported_input` event/warning; loose top-level videos still process normally as HTML storyboards.
* **Image with multiple takeaways:** A dense screenshot may produce multiple `items`; the per-image Markdown renders one `##` section per item and adds `categories:` frontmatter when categories differ. Empty `items` lists are allowed and produce a minimal note.
* **Paths with special characters / line continuation in PowerShell:** Use the backtick `` ` `` only at the end of a line as a line-continuation character, and quote URLs such as `--attach "http://127.0.0.1:4096"`.
* **Inbox item is skipped unexpectedly:** State is content-hash based (`state.json`). Unchanged SHA-256 content is intentionally skipped; use `python -m pipeline inbox --force` to reprocess anyway. For bundle folders the hash covers all nested files.
* **Inbox item landed in the wrong domain:** Put it under `inbox/<domain>/...` for explicit routing, or add matching keywords for that domain in `shared/CONTEXT_INDEX.md`; use `--default-domain` to change the fallback. Inspect `inbox_domain_routed` events and `state.json` to verify.
* **No MOC note appears:** MOCs are generated when a tag appears on at least `--moc-min-notes` (default 5) generated notes. Check frontmatter `tags:` on generated wiki notes and the `wiki_synced` event/tool output; MOC files are named `MOC - <tag>.md`.
* **A wiki note looks stale or has an old link:** Re-run `python -m pipeline inbox --force` (or delete the item's entry in `state.json`) to reprocess it; links and MOC indexes are rebuilt automatically at the end of each inbox pass (`wiki_synced` event). In the TUI, **Refresh Wiki** reloads the table/preview after a pass.
* **Inbox raw file was not archived:** Archiving only happens after successful extraction and wiki write. Failed items remain in `inbox/` with error details in `work\_logs\<item>\run.json`; `--no-archive` intentionally leaves successful inputs in place.
* **Obsidian wikilinks in generated notes:** Generated file names equal sanitized frontmatter titles, so `[[Note Title]]` resolves without aliases. Invalid filename characters (`<>:"/\|?*#^[]`) are replaced with spaces; colliding user notes are never overwritten — the generated note gets a numbered title such as `Note Title (2)`. External/user notes participate as link targets but are never rewritten.
* **A staged skill never becomes active:** That is intentional. Review with `python -m pipeline context skills list` or the TUI **Skills** tab, then run `skills approve --domain ... --slug ...` (or click **Approve / Promote**). Rejected skills move to `_rejected` and are not re-drafted; delete the `_rejected/<slug>` folder if you want detection to reconsider it later.
* **Skill candidate seems missing or noisy:** Detection only considers `Process/Workflow` / `Instructions` notes with a shared non-generic tag or title token across at least 2 distinct raw capture sources (`sources` base labels). One-source or non-procedural notes never stage; generic tags like `process`, `workflow`, `instructions`, `guide` are ignored. Refine note tags or use the exclude/delete route if needed.
* **`CONTEXT.md` is truncated at the line cap:** Expected. Keep it as a hot entrypoint; full details remain in `MEMORY.md`, `wiki/`, and `skills/`. Raise `--max-context-lines` up to the hard 250 ceiling or move extra detail into memory/wiki notes.
* **Memory entry did not stick / duplicate title:** `memory add` matches existing entries by title within the same section and updates them (details non-empty replaces; sources/tags merge). Auto entries are keyed `wiki-<slug>` and may move sections when wiki tags change; manual entries are preserved. Inspect structured state with `python -m pipeline context memory list --domain ... --json`.
* **Bridge file points to wrong hub path:** `context bridge` uses `--root` as the display path; pass `--hub-root "C:/path/to/hub"` to write a different path string (e.g., when the generated `CLAUDE.md`/`AGENTS.md` lives outside the hub).
