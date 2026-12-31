# Video Storyboard Studio

**Turn technical videos and screenshot folders into clean, deduplicated visual storyboards and Markdown knowledge notes — with an auditable decision trail.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![ffmpeg](https://img.shields.io/badge/ffmpeg-required-007808)
![faster-whisper](https://img.shields.io/badge/faster--whisper-local%20ASR-62d26f)
![OpenCode](https://img.shields.io/badge/OpenCode-agentic%20synthesis-000000)
![Tests](https://github.com/miguelcarrillo/video-storyboard-studio/actions/workflows/tests.yml/badge.svg)

![Video Storyboard Studio output](docs/screenshots/storyboard.png)

A hybrid pipeline that converts technical videos into two-column HTML storyboards: concise takeaways on the left, the matching key frame on the right, and a full trajectory log behind the scenes.

Built for tutorials, talks, code walkthroughs, and diagram-heavy videos where the transcript alone loses the visual context — but a wall of screenshots is not a summary either.

---

## Why this exists

Technical videos contain two kinds of signal at once:

- **What is being said** — concepts, steps, pitfalls, comparisons.
- **What is on screen** — diagrams, code evolution, UI state, architecture.

Feeding only the transcript to an LLM loses the visuals. Dumping frames or raw OCR loses the point. Asking a model to do everything in one shot is hard to validate and hard to debug.

**Video Storyboard Studio splits the work:**

- **Deterministic Python** handles media work: audio extraction, frame sampling, perceptual-hash frame deduplication, local transcription with `faster-whisper`, schema validation, chunk stitching, and HTML/Markdown rendering.
- **OpenCode + strict prompts** handle interpretation: selecting substantive moments, matching the right frame with visual-lag awareness, generalizing titles, writing short takeaways under an anti-narration rule, and extracting screenshots into normalized knowledge items.
- **A trajectory log** records what was used, ignored, merged, or uncertain, so output quality is reviewable instead of opaque.

The same pipeline also works on **screenshots** (one clean Markdown note per image) and **topic screenshot folders** (a two-pass, deduplicated Markdown guide per subfolder).

---

## Features

- **Two-column visual storyboards** — clean HTML with the takeaway left and representative frame right, styled with the included System Design tokens and embedded JetBrains Mono font.
- **Text-only reading mode** — one click on **Hide images / Show images** collapses all frames into a pure text flow; works for print too.
- **Clean card hierarchy** — title first, compact metadata row beneath it (category pill, timestamp/range, card index), no oversized summary banner.
- **Evidence-first synthesis** — transcript segments and candidate frames are passed together; the agent inspects up to +2–4s after speech starts to catch visual reveal lag.
- **Zero visual narration** — titles generalize the underlying concept; summaries avoid “as shown in the diagram…” bloat.
- **Smart card merging** — consecutive beats with an unchanged primary visual can become one card with a generalized title, combined takeaway, optional `sub_points` bullets, a chosen representative frame, and a timestamp range like `01:27–01:32`.
- **pHash frame deduplication** — near-identical frames are dropped before the agent sees them, keeping prompts lean.
- **Long-video time-window chunking** — overlapping windows (`600s` with `20s` overlap by default, auto at ≥15 min), cached per-window JSON with prompt/language/model/input fingerprints (stale caches regenerate automatically; `--force-rechunk` overrides), boundary deduplication, and merged output.
- **Bilingual output** — `--output-language en|es` switches both the generated storyboard text and HTML interface labels.
- **Auditable artifacts** — `storyboard.json` (including per-chunk `chunk_summaries`), `trajectory.json` (with pipeline version, language, model, and prompt hash), `trajectory.md`, raw attempt logs, and cached chunk files in `work/videos/<stem>/`.
- **Screenshot/image notes** — pHash-deduped screenshots are analyzed with vision via OpenCode (`prompts/screenshot_final.md`) into normalized `image_note` items: a simple image usually yields one item, while a dense/composite image can yield multiple atomic items. Each image gets a clean Markdown note with YAML frontmatter (`source`, `captured_at` from EXIF/mtime, `category`, `tags`) and zero visual narration.
- **Two-pass image bundle guides** — in `--batch-mode bundle`, each immediate subfolder of `--inputs-dir` becomes one topic bundle: pass 1 extracts cached per-image items, pass 2 merges overlapping points, enforces logical ordering (Concept → Process/Workflow → Comparison → Pitfalls → References/Diagrams), validates `source_refs` against real filenames, and renders one coherent Markdown guide. Loose images in the top-level folder remain individual notes.
- **Content-based output filenames** — image notes and bundle guides default to an ASCII slug of the generated title (e.g. `IMG_8126_cropped.md` → `rol-del-design-engineer-puente-entre-diseno-y-desarrollo.md`), with `--filename-mode source` for original stems and `--slug-max-length` to cap length. Video HTML output remains source-stem based. Collisions get deterministic `-2`, `-3` suffixes via `work/_outputs.json`; renamed unmodified outputs are cleaned up while user-edited files are kept and logged.
- **Textual TUI** — optional local terminal UI (`python -m pipeline tui`) over the headless service/events layer: Run tab for video/image/bundle jobs, Jobs queue with progress + active-job cancel, live Events log, Outputs browser, Inbox/Wiki browsers (scan/process inbox, browse notes + preview + open), Context/Skills review tabs (sync/preview CONTEXT.md/MEMORY.md, approve/reject staged skills), and a Settings form mirroring the CLI flags.
- **Periodic inbox processor + Obsidian-compatible wiki (M3)** — `python -m pipeline inbox` scans `inbox/<domain>/...` (or auto-classifies `inbox/` / `inbox/unclassified/` via `shared/CONTEXT_INDEX.md`), hashes items against an idempotent `state.json` registry, runs the existing video/image/bundle extraction pipelines under hidden provenance logs (`work/_logs/`), writes atomic `domains/<domain>/wiki/<Note Title>.md` notes with valid reciprocal `[[wikilinks]]`, generates `MOC - <tag>.md` Map of Content indexes when a topic tag reaches 5 notes, links wiki notes bidirectionally with companion HTML storyboards (`[Open Visual Storyboard](../storyboards/<stem>.html)` + `#wiki-links` backlinks), and archives completed raw inputs under `processed/`.
- **Domain context, memory tiers, skills & bridges (M4)** — each domain gets a strictly line-capped hot `CONTEXT.md` (default 240 / max 250 lines), readable `MEMORY.md` + structured `memory.json` separating **Validated Baseline**, **Active Experiments**, and **Ruled-Out Approaches**, recurring procedural patterns drafted as modular staged `SKILL.md` candidates requiring explicit human approval/rejection (never auto-activated), and thin cross-tool bridge templates for OpenCode/AGENTS.md, Claude/CLAUDE.md, Gemini CLI and generic agents.
- **Explicit KB publishing (M5)** — `python -m pipeline kb-publish` translates generated hub wiki notes into the shared KB: Markdown resource stubs (`type: resource`, `source: eval-storyboard`, KB-only frontmatter) in `markdown/03-Resources/auto/`, and companion HTML storyboards (+ `assets/`) in `library/generated/video-summaries/`. The hub stays local-only and read-only; publishing is explicit, idempotent, and never overwrites foreign stubs without `--force`.
- **Resilient, bounded execution** — one `PipelineConfig` drives the CLI, TUI and service; `--max-workers` (default 4) bounds a thread pool over image extraction, bundle pass 1 and chunk windows; OpenCode runs under a 600s timeout and is killed on cancel; the error taxonomy retries only transient/validation failures (never programming errors); `work/` is namespaced by kind (`videos/`, `images/`, `bundles/`), state/output indexes are content-addressed, and an exclusive lock stops concurrent inbox runs.
- **Local preprocessing** — only the synthesis step calls OpenCode; audio extraction, frame filtering, transcription, image hashing, and resizing stay on your machine.

---

## How it works

```mermaid
flowchart LR
    A[Video file] --> B[ffmpeg<br/>16 kHz mono WAV + sampled frames]
    B --> C[pHash frame dedupe]
    B --> D[faster-whisper<br/>timestamped transcript]
    C --> E[Optional time-window chunking]
    D --> E
    E --> F[OpenCode + prompts/agent_final.md<br/>language, window & anti-narration rules]
    F --> G[Validate & split JSON<br/>chunk-boundary dedupe]
    G --> H[output/&lt;stem&gt;.html]
    G --> I[storyboard.json<br/>trajectory.json + trajectory.md]
```

1. **Extract** — `ffmpeg` writes a 16 kHz mono WAV and samples frames at the configured FPS (downscaled to `--max-width`).
2. **Deduplicate** — each sampled frame is compared to the previous kept frame via perceptual hash (`imagehash.phash`); minor cursor jitter and static segments are discarded.
3. **Transcribe** — `faster-whisper` runs locally with VAD filtering and produces timestamped segments.
4. **Synthesize** — OpenCode reads `prompts/agent_final.md` plus a JSON payload of transcript segments and candidate frame metadata, and returns ONLY a structured JSON object.
5. **Validate** — Python checks the schema, validates frame filenames, normalizes categories, timestamp ranges, and optional sub-points.
6. **Chunk long videos** — when enabled (or auto above the threshold), each overlapping window is analyzed separately, cached, then merged with boundary deduplication.
7. **Render** — final HTML plus structured JSON and audit trajectory logs are written locally.

### Screenshot and bundle flow

```mermaid
flowchart LR
    A[Screenshot / image] --> B[EXIF captured_at + pHash dedupe]
    B --> C[OpenCode + prompts/screenshot_final.md]
    C --> D[Validate normalized image_note items<br/>cache under work/.../items/]
    D --> E[output/&lt;title-slug&gt;.md<br/>YAML frontmatter + clean note]
    D --> F{--batch-mode bundle?}
    F -->|subfolder| G[Pass 2: OpenCode + prompts/bundle_final.md]
    G --> H[Validate source_refs + ordering<br/>output/&lt;bundle-title-slug&gt;.md]
```

- **Per-file images** (`--input-type image`, default `--batch-mode per-file`) are processed recursively and individually. Output filenames default to the generated title slug; `--filename-mode source` or an empty/generic title falls back to flattened source names like `folder__image.md`.
- **Bundle folders** (`--batch-mode bundle`): each immediate subfolder of `--inputs-dir` is one bundle; loose top-level images stay individual notes and loose videos use the normal storyboard flow. M2 bundles are images-only — video files inside bundle folders are ignored with a logged warning.
- **Deterministic markdown only in M2** — images and bundles emit `.md`; the optional HTML bundle renderer is a post-M2 enhancement.

---

## Screenshots

| Visual storyboard | Text-only flow (`Hide images`) |
| --- | --- |
| ![Storyboard with frames](docs/screenshots/storyboard.png) | ![Text-only storyboard mode](docs/screenshots/text-only.png) |

The generated HTML is self-contained apart from the referenced frame images: fonts and styles are embedded, there are no external CSS/JS requests, and **Print / Save PDF** uses print-specific styles. The example screenshots above are generated from a synthetic demo storyboard rendered by the pipeline's HTML renderer.

---

## Quick start (Windows PowerShell)

### 1. Prerequisites

- **Python 3.10+** (tested with Python 3.14)
- **ffmpeg** available on `PATH`
- **OpenCode CLI** available on `PATH` and authenticated (the pipeline invokes `opencode run`)
- Git (optional for downloading the repo)

Check they are visible:

```powershell
python --version
ffmpeg -version
opencode --version
```

### 2. Clone and set up a virtual environment

```powershell
git clone https://github.com/miguelcarrillo/video-storyboard-studio.git
cd video-storyboard-studio

python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
pip install -r requirements.txt
```

If PowerShell blocks script activation, allow it for the current window only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

You can also skip activation and call the venv interpreter directly: `.\.venv\Scripts\python.exe build_storyboard.py ...`

### 3. Add a video and run

```powershell
New-Item -ItemType Directory -Force -Path .\videos, .\work, .\output | Out-Null
Copy-Item "C:\path\to\your-video.mp4" .\videos\
```

The first run downloads the Whisper model (`base` by default) and then processes every video in `videos/`:

```powershell
python build_storyboard.py `
  --sample-fps 1.0 `
  --hash-threshold 5 `
  --attach "http://127.0.0.1:4096"
```

> `--attach` is optional. Without it, the script spawns `opencode run` directly for each request. With a persistent local server you avoid cold-start overhead per video/chunk.

To start that persistent server in a second terminal:

```powershell
.\serve_opencode.ps1 -Port 4096
```

If the server requires authentication, set `$env:OPENCODE_PASSWORD` in the terminal running the script. See `USER_MANUAL.md` for details.

### 4. Open the result

```powershell
Start-Process ".\output\<video-stem>.html"
```

Each output HTML sits beside its structured data in `work\<video-stem>\`:

```text
work\<stem>\
├── audio.wav
├── transcript.json
├── candidate_frames.json
├── frames\                    # deduplicated JPGs referenced by the HTML
├── chunks\                    # cached per-window results for long videos
├── storyboard.json            # validated moments
├── trajectory.json            # machine-readable decision log
├── trajectory.md              # human-readable audit log
└── raw_attempt_*.txt          # raw OpenCode responses
output\
└── <stem>.html                # final two-column storyboard
```

### 5. Screenshots and image bundles

Drop screenshots into a folder (optionally with one subfolder per topic) and point `--inputs-dir` at it:

```powershell
# Per-file image notes (default): every image becomes its own note
python build_storyboard.py `
  --inputs-dir .\screenshots `
  --input-type image `
  --attach "http://127.0.0.1:4096"

# Bundle mode: each immediate subfolder becomes one Markdown guide;
# loose top-level images remain individual notes
python build_storyboard.py `
  --inputs-dir .\screenshots `
  --input-type image `
  --batch-mode bundle `
  --hash-threshold 5 `
  --output-language es `
  --attach "http://127.0.0.1:4096"
```

Screenshot outputs:

```text
work\
├── images\<image_stem>\       # (or bundles\<bundle_name>\ for bundle mode)
│   ├── items\<slug>\
│   │   ├── image.jpg          # orientation-corrected, downscaled working copy
│   │   ├── result.json        # normalized image_note items + trajectory
│   │   ├── meta.json          # cache fingerprint (prompt/language/model/image/max-width)
│   │   └── raw_attempt_*.txt
│   ├── items.json             # standalone image aggregate (or items_pass1.json for bundles)
│   ├── bundle.json            # merged bundle document (bundle mode)
│   ├── bundle_result.json / bundle_meta.json   # pass-2 cache (bundle mode)
│   └── trajectory.json / trajectory.md         # includes output_file / output_slug / filename_mode
├── videos\<video_stem>\       # audio, transcript, frames, chunks, storyboard.json, trajectory
├── _outputs.json              # content-hash keyed output ownership (relative output_root)
├── _logs\                     # run/dedupe logs, namespaced by kind
└── _jobs\                     # service job state/events
output\
└── <title-slug>.md            # image note or bundle guide; <source-stem>.md with --filename-mode source
```

- EXIF `DateTimeOriginal` is used for `captured_at` when available, otherwise file mtime.
- Accidental duplicate screenshots are dropped with pHash dedupe; duplicate decisions are logged in trajectory/events.
- Output filenames default to `--filename-mode content`: diacritics stripped, lowercase ASCII words joined by hyphens, capped by `--slug-max-length` (80). Example: title `Rol del Design Engineer: puente entre diseño y desarrollo` → `rol-del-design-engineer-puente-entre-diseno-y-desarrollo.md`.
- `--filename-mode source` restores legacy stem filenames (e.g., `IMG_8126_cropped.md`) for image notes/bundles. Video HTML still always uses the video stem.
- `work/_outputs.json` tracks content-hash → filename ownership (`image:<file-sha256>`, `bundle:<tree-sha256>`; `output_root` relative to `work/`) so moving the project keeps the index. Duplicate titles become `-2`, `-3`, and unindexed existing files are never overwritten in content mode. If a title changes on rerun, an unmodified previous generated file is removed; a user-modified previous file is kept and logged with an `output_renamed` event. Work/cache directories are namespaced by kind (`work/videos`, `work/images`, `work/bundles`); legacy flat cache dirs are still reused.
- Changing the prompt, language, model, image, or `--max-width` invalidates the corresponding image cache automatically; `--force-rechunk` bypasses image and bundle caches.
- M2 bundles are images-only; video files inside bundle subfolders are skipped with a warning in events/logs.

---

## TUI v0.1

A thin Textual TUI wraps the same job service and event stream for local, non-CLI operation:

```powershell
python -m pipeline tui
```

Tabs:

- **Run** — choose **Video storyboard**, **Single image note**, or **Image bundle folder**, enter the input path (or click **Browse…** for an in-app folder/file browser with type filtering, navigation, Select All and multi-select), and **Add to Queue**. The **Destination** selector supports **Local output only** (writes HTML/Markdown to `output/`), **Knowledge Hub** (processes the selected inputs directly into `domains/<domain>/` without copying or archiving them from their source folder; choose an existing domain, auto-route, or type a new domain), and **Knowledge Hub + KB** (same hub processing, then one batch publish to the configured KB with optional reindex). Jobs run sequentially on a background worker.
- **Jobs** — live queue table (Job ID, Type, Source, Status, Progress, Output), active-job progress bar, **Cancel Active Job** (`cancel_event`, cached work remains resumable), **Open Selected Output**, **Publish Selected to KB** (manual retry/publish for a completed Knowledge Hub batch using the current KB settings), and **Refresh Jobs** (reloads persisted `work/_jobs/`).
- **Events** — live structured event log (same events as `--events-jsonl`, quiet in the terminal), with **Clear Event Log**.
- **Outputs** — HTML/Markdown files in the current output directory, **Refresh Outputs**, and **Open Selected Output** in the OS default app.
- **Inbox** — **Scan Inbox** lists discovered inbox items with explicit/auto routing, new/modified/unchanged hash status, and SHA-256 prefix; **Process Inbox** queues one idempotent inbox pass on the same sequential worker (with progress, live events, cancellation through **Cancel Active Job**); **Open Hub** opens the configured hub root.
- **Wiki** — domain filter, table of atomic notes/MOCs (domain, kind, title, tags, file), raw Markdown preview, **Refresh Wiki**, and **Open Selected Note** in the OS default app.
- **Context** — domain selector + **CONTEXT.md / MEMORY.md** document toggle, **Sync Context** (rebuild memory/context/skills from the wiki), raw Markdown preview, and **Open Selected Doc** in the OS default app.
- **Skills** — review table of staged/active/rejected skills (domain, state, slug, title, updated), raw `SKILL.md` preview, **Approve / Promote** (staged → active), **Reject** (staged → `_rejected`, never re-staged), **Open SKILL.md**, and **Refresh Skills**.
- **Settings** — all main CLI options: paths/prompts, knowledge hub root + inbox/processed/domains/shared/state paths, MOC threshold, fallback domain, archive/force switches, `CONTEXT.md` line cap, KB vault root + reindex-after-publish switch, OpenCode model/server/output language, max width, pHash threshold, max retries, force rechunk, filename mode/slug length, Whisper model/device, sample FPS, chunk mode/threshold/seconds/overlap, skip prep.

The TUI contains no pipeline logic: it builds service requests (`VideoJobRequest` / `ImageJobRequest` / `BundleJobRequest` / `InboxRequest` / `HubBatchRequest` / `KbPublishRequest`) and calls `pipeline.service`, `pipeline.inbox`, `pipeline.kb_publish`, `pipeline.context`, and `pipeline.skills` directly, persisting job state/events under `work/_jobs/` and inbox provenance under `work/_logs/`. Hub/KB batches use explicit item lists passed to `process_inbox(..., items=...)`; multiple selected files become one batch and KB publishing/reindexing runs once after all items finish. Keyboard: `Ctrl+Q` quits; the browser modal supports Enter/Open, Space/select, and Esc/cancel.

---

## Inbox processor & Obsidian-compatible wiki (M3)

The optional knowledge-hub layer keeps visual storyboards first-class while automating periodic ingestion into a plain-Markdown Obsidian vault.

### Quick start

```powershell
# 1. Scaffold inbox/, processed/, domains/, shared/CONTEXT_INDEX.md, work/_logs/ and state.json
python -m pipeline inbox --init

# 2. Drop raw captures into domain folders (or inbox/ / inbox/unclassified/ for auto-routing)
#    inbox/backend-development/video.mp4
#    inbox/backend-development/screenshot.png
#    inbox/backend-development/topic-folder/   (images -> bundle)
#    inbox/unclassified/fastapi-notes.png      (auto-classified by CONTEXT_INDEX.md keywords)

# 3. Inspect what would run, then process (manual or scheduled via Windows Task Scheduler)
python -m pipeline inbox --dry-run
python -m pipeline inbox --attach "http://127.0.0.1:4096"
```

### Knowledge-hub layout

```text
knowledge-hub/
├── inbox/                               # Raw landing zone (domain folders or unclassified)
├── processed/                           # Archived raw inputs after successful extraction
├── domains/
│   └── <domain>/
│       ├── wiki/                        # Atomic Obsidian notes + "MOC - <tag>.md" indexes
│       └── storyboards/                 # Companion HTML storyboards + assets/<stem>/frames
├── shared/CONTEXT_INDEX.md              # Domain routing map (names + keywords/descriptions)
├── work/_logs/<kind>/<item>/            # Hidden provenance: trajectory.json, events.jsonl, run.json
├── work/_inbox.lock                     # Exclusive lock while an inbox run is active
└── state.json                           # Idempotent content-hash registry (`<kind>:<sha256>`)
```

Behavior:

- **Discovery** — each domain folder (e.g. `inbox/backend-development/`) routes explicitly; loose top-level files/images and `inbox/unclassified/...` are auto-classified from `shared/CONTEXT_INDEX.md` keywords (filename first, then extracted titles/tags/summary), falling back to `unclassified` (configurable with `--default-domain`). Immediate image subfolders become bundles; loose videos/images stay individual.
- **Idempotent state registry + run lock** — `state.json` is keyed by content hash (`<kind>:<sha256>` for files, `<kind>:<tree-sha256>` for bundle folders) and records source/processed paths, domain, produced wiki notes, storyboard link and provenance logs. Renaming or moving an input keeps its record; unchanged completed items are skipped and never duplicate notes; modified files are reprocessed and update existing notes in place. Legacy path-keyed entries are still read when their hash matches. An exclusive `work/_inbox.lock` rejects concurrent inbox runs, so two passes cannot corrupt state or duplicate notes. Use `--force` to reprocess anyway.
- **Single storyboard note per video** — videos are written as one `kind: "storyboard_note"` note in `domains/<domain>/wiki/<Video Title>.md` (not one note per moment): its body mirrors the HTML storyboard text without images, with one `##` card section per moment (localized category, timestamp, index, summary, sub-points) and a hub-local storyboard link. Image/bundle items still use atomic `kind: "wiki_note"` notes. Note filenames are sanitized titles so Obsidian resolves `[[Note Title]]` links without aliases. Same-title updates union tags/sources/storyboards and update the body; user-authored notes with a colliding title are never overwritten (the generated note gets a numbered title).
- **Valid reciprocal wikilinks** — after each pass, notes in the same domain are linked by shared tags (weighted) and title-token overlap into a `## Related` section. Only existing notes are linked and generated notes link both ways; external notes are never rewritten. User notes in the vault still participate as link targets.
- **Map of Content indexes** — when a topic tag appears on at least 5 generated notes (`--moc-min-notes`), a lightweight `MOC - <tag>.md` index is created/updated with links to those notes; MOCs are excluded from note counts and related-link computation.
- **Bidirectional storyboards** — videos become companion `domains/<domain>/storyboards/<stem>.html` with frames copied to `storyboards/assets/<stem>/`; wiki notes include `[Open Visual Storyboard](../storyboards/<stem>.html)` and the HTML gets a `#wiki-links` section linking back to its generated wiki notes.
- **Archive + hidden provenance** — completed raw inputs move to `processed/<domain>/...` preserving relative paths (collision-safe `-<hash8>` suffixes keep older archived versions; identical re-drops are deduplicated). Each item's `trajectory.json`, extraction `events.jsonl`, and `run.json` stay under `work/_logs/<kind>/<item>/` so the Obsidian vault stays clean. `--no-archive` keeps raw inputs in `inbox/`.
- **Events** — `--events-jsonl` emits `inbox_scan_completed`, `inbox_item_started` / `inbox_item_completed` / `inbox_item_skipped` / `inbox_item_failed`, `inbox_domain_routed`, `wiki_note_written`, `wiki_storyboard_linked`, `wiki_synced`, `context_synced`, `inbox_run_completed` plus wrapped extraction events (each with `item`).

---

## Domain context, memory tiers, skills & bridges (M4)

M4 turns the wiki into reusable grounding for any external AI tool while keeping human control over what becomes "truth".

### Per-domain files

```text
domains/<domain>/
├── CONTEXT.md                          # hot entrypoint (strictly capped, default <= 240 / max 250 lines)
├── MEMORY.md                           # readable mirror of the 3 memory tiers
├── memory.json                         # canonical structured memory
├── wiki/                               # M3 atomic notes + MOCs
├── storyboards/                        # companion HTML storyboards + assets
└── skills/
    ├── <slug>/SKILL.md                 # approved ACTIVE skills
    ├── _staging/<slug>/SKILL.md        # candidates awaiting explicit human review
    └── _rejected/<slug>/SKILL.md       # rejected candidates (audit trail; never re-staged)
```

### Commands

```powershell
# Scaffold hub + shared/adapters bridge templates + refresh context
python -m pipeline context init --domain backend-development

# Rebuild memory (tag-derived), staged skills, MEMORY.md and CONTEXT.md
python -m pipeline context sync [--domain backend-development] [--max-context-lines 240]

# Manage structured memory tiers:
python -m pipeline context memory add --domain backend-development --section baseline `
  --title "Use FastAPI" --details "Primary API framework." --source "processed/backend-development/api.mp4" --tag python
python -m pipeline context memory list --domain backend-development [--json]
python -m pipeline context memory remove --domain backend-development --section baseline --entry "Use FastAPI"

# Review staged skills:
python -m pipeline context skills list [--domain backend-development] [--json]
python -m pipeline context skills sync [--domain backend-development]
python -m pipeline context skills approve --domain backend-development --slug deployment
python -m pipeline context skills reject --domain backend-development --slug debugging --reason "Too noisy"

# Cross-tool bridges:
python -m pipeline context bridges
python -m pipeline context bridge --target claude --domain backend-development --output .\CLAUDE.md
```

### Behavior

- **Tiered memory (`memory.json` + `MEMORY.md`)** — three explicit sections: **Validated Baseline**, **Active Experiments**, and **Ruled-Out Approaches**. Entries carry title, details, sources, tags, and timestamps. `memory.json` is canonical; `MEMORY.md` is regenerated as a readable mirror. CLI additions and wiki tag-derived entries (`baseline`, `validated`, `standard`, `decision`, `stack`, `architecture`, `best-practice`, `recommended`, `adopt`; `experiment`, `experimental`, `poc`, `prototype`, `trial`, `spike`; `ruled-out`, `rejected`, `avoid`, `anti-pattern`, `deprecated`, `do-not-use`) are merged without duplicating titles; auto entries keep an `*(auto)*` marker.
- **`CONTEXT.md` hot entrypoint** — generated with Current Baseline, Active Goals & Experiments, Rules & Guardrails (Pitfall wiki links), Ruled-Out Approaches, Active Skills, Staged Skills (explicitly unapproved), Key Wiki Notes (`[[wikilinks]]`), Companion Storyboards (relative links), and Related Files. Strictly capped at `--max-context-lines` (default 240, hard ceiling 250); if content exceeds the cap, sections are bounded and the tail is truncated with an explicit pointer to `wiki/`, `MEMORY.md`, and `skills/`. Rendering is idempotent: unchanged content keeps its `updated_at` and is not rewritten.
- **Candidate skill drafting** — recurring procedural patterns (wiki notes in `Process/Workflow` or `Instructions` sharing a non-generic topical tag or title token across **at least 2 distinct raw capture sources**) are drafted into `skills/_staging/<slug>/SKILL.md` with description, numbered procedure (union of note key points), related wiki links, optional guardrail pitfalls, sources, and review commands. Staging is idempotent (timestamps preserved on unchanged content). Approved or rejected slugs are not re-staged automatically.
- **Human approval/rejection** — `skills approve` moves `_staging/<slug>` to active `skills/<slug>/SKILL.md` with `status: active`, `approved_by: human`, `approved_at`, and an active status body; `skills reject` moves it to `skills/_rejected/<slug>/SKILL.md` with `status: rejected` and reason. Nothing is activated automatically by inbox or sync.
- **Inbox integration** — every successful `python -m pipeline inbox` pass automatically refreshes memory/context/skills for existing domains (`context_synced` event) and preserves unchanged files/timestamps.
- **Cross-tool bridges** — `shared/adapters/` gets thin templates: `AGENTS.md` (OpenCode / generic coding agents), `CLAUDE.md` (Claude / Claude Code), `GEMINI.md` (Gemini CLI), `AGENT_CONTEXT.md` (generic prompt snippet), and a README. Each tells the tool to read `shared/CONTEXT_INDEX.md`, confirm the active domain, read `CONTEXT.md` then `MEMORY.md`, follow wiki links/storyboards, ignore `_staging` skills, check baseline/ruled-out before proposing alternatives, frame alternatives as experiments, and record settled decisions via `context memory add`. `context bridge` renders a concrete version for a domain/output path.

---

## Publishing to the KB (M5)

The hub is local-only. The shared KB (`kb/markdown/` git-synced text plane + `kb/library/` reference plane) is a separate destination, and writing into it is an **explicit, person-triggered publish step**:

```powershell
# Preview what would be published (no writes)
python -m pipeline kb-publish --kb-root C:\Users\coman\kb --dry-run

# Publish generated wiki notes + companion storyboards into the KB
python -m pipeline kb-publish --kb-root C:\Users\coman\kb

# Publish and trigger the KB's incremental hermes-scout reindex on demand
python -m pipeline kb-publish --kb-root C:\Users\coman\kb --reindex

# Only one domain, or overwrite a foreign stub
python -m pipeline kb-publish --kb-root C:\Users\coman\kb --domain backend-development
python -m pipeline kb-publish --kb-root C:\Users\coman\kb --force
```

`--kb-root` defaults to `$KB_ROOT` or `~/kb`; it must contain both `markdown/` and `library/`.

| Hub output | KB destination |
|---|---|
| Generated atomic wiki note (`domains/<domain>/wiki/<Title>.md`) | `markdown/03-Resources/auto/<slug>.md` (`type: resource`) |
| Companion storyboard (`domains/<domain>/storyboards/<stem>.html`) | `library/generated/video-summaries/<stem>.html` |
| Storyboard frames (`storyboards/assets/<stem>/...`) | `library/generated/video-summaries/assets/<stem>/...` |

Behavior:

- **Translation boundary** — the hub tree is never modified or re-rooted; only an explicit run reads it. Storyboard `#wiki-links` backlinks to hub-local notes are stripped from the published HTML copy.
- **KB vocabulary only** — stubs carry `title`, `type: resource`, `tags`, `created`, `updated`, `source: eval-storyboard`. Hub-only properties (`kind`, `domain`, `category`, `summary`, `sources`, `storyboards`, `schema_version`, `generated_by`, `updated_at`) never enter the vault frontmatter. The `domain` becomes a tag (alongside `generated`, `auto`, and the note's tags). For a video, the body is the single storyboard document mirroring the HTML cards (title, each card's category/timestamp/index, summary and sub-points, no images) followed by `source`/`html`/`processed` pointers; image/bundle stubs keep the short summary + pointer shape.
- **Idempotent snapshots** — unchanged notes/storyboards/assets are not rewritten; `created` is preserved when a note changes and `updated` moves to the publish date. Slugs are content-based (`slugify_title`), with a `<slug>-<domain>` suffix when two domains share a title. Colliding storyboard filenames are similarly renamed with their `assets/` paths rewritten.
- **Safety** — an existing target stub is only overwritten when it carries `source: eval-storyboard`; otherwise it is reported as a conflict and left alone (exit code 1) unless `--force` is passed. MOCs and non-generated hub notes are skipped. Writes are atomic (`.tmp` + replace) and `--dry-run` touches nothing. The pipeline only writes the working tree; it never commits or pushes (Obsidian Git is the single auto-pusher per desktop).
- **On-demand reindex** — pass `--reindex` to trigger the KB's incremental `hermes-scout` index right after a publish that changed something (`<kb>/agents/scripts/reindex.ps1`/`reindex.sh` if present, otherwise the `hermes-scout` CLI). With no changes, a dry run, or a reindex failure it reports `kb_reindex_skipped` / `kb_reindex_failed`; the daily `KB-Reindex` task stays as a safety net.
- **Events** — `--events-jsonl` emits `kb_publish_started`, `kb_note_published` / `kb_note_unchanged` / `kb_note_conflict`, `kb_storyboard_copied` / `kb_storyboard_unchanged` / `kb_storyboard_missing`, `kb_reindex_started` / `kb_reindex_completed` / `kb_reindex_skipped` / `kb_reindex_failed`, and `kb_publish_completed`.

---

## Long videos and chunking

Long videos can produce hundreds of candidate frames and oversized prompts. Time-window chunking analyzes overlapping segments, caches each window, and stitches a unified storyboard.

Auto mode is on by default for videos ≥ 15 minutes (`900s`). Force it with `--chunk-mode on`:

```powershell
$env:OPENCODE_PASSWORD = "your-server-password"   # if your server requires auth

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

- Lower `--sample-fps` (e.g., `0.5`) and raise `--hash-threshold` (e.g., `7`) for slide-heavy talks to keep prompts lean.
- Completed chunks are saved as `work\<stem>\chunks\chunk_XX_....json` with a matching `.meta.json` fingerprint. Re-running the same command resumes from matching cached chunks.
- Changing the prompt, `--output-language`, model, window settings, transcript, or frames makes affected chunks stale; they are detected and regenerated automatically. Use `--force-rechunk` to ignore all cached chunks explicitly.
- Use `--skip-prep` to reuse existing `transcript.json` and `candidate_frames.json` and re-run only synthesis + rendering.

---

## Output language

```powershell
# English (default)
python build_storyboard.py --output-language en

# Spanish
python build_storyboard.py --output-language es
```

`--language` is accepted as an alias. The chosen language is injected into the agent prompt (titles, summaries, sub-points, trajectory text) and also localizes the HTML interface (`Print / Save PDF`, `Hide images`, category labels). Allowed category enum values and JSON keys remain canonical English for reliable validation.

---

## CLI reference (`build_storyboard.py`)

| Flag | Default | Purpose |
| :--- | :--- | :--- |
| `--inputs-dir` / `--videos-dir` | `videos` | Folder containing input videos and/or images (images: `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`) |
| `--input-type` | `auto` | Input kind to process: `auto` (detect from extensions), `video`, or `image` |
| `--batch-mode` | `per-file` | `per-file`: every image individually (recursive). `bundle`: each immediate subfolder is one bundle; loose top-level images/videos stay individual |
| `--output-format` | `auto` | `auto` (video → HTML, image/bundle → Markdown) or `md` (image/bundle only in M2) |
| `--filename-mode` | `content` | Image/bundle output names: `content` (generated-title slug) or `source` (original stem). Video HTML always uses its source stem |
| `--slug-max-length` | `80` | Maximum length for content-based output filename slugs |
| `--excluded-dir` | `excluded` | Folder whose filenames are listed as ignored in trajectory logs |
| `--work-dir` | `work` | Working directory for audio, frames, transcripts, image caches, JSONs |
| `--output-dir` | `output` | Output directory for rendered `.html` storyboards and `.md` notes/bundles |
| `--prompt-file` | `prompts/agent_final.md` | Video storyboard extraction prompt |
| `--image-prompt-file` | `prompts/screenshot_final.md` | Screenshot/image extraction prompt (also bundle pass 1) |
| `--bundle-prompt-file` | `prompts/bundle_final.md` | Bundle pass-2 coherence/merge prompt |
| `--whisper-model` | `base` | `faster-whisper` model size (`tiny`, `base`, `small`, `medium`, `large-v3`) |
| `--device` | `cpu` | Whisper inference device (`cpu` or `cuda`) |
| `--sample-fps` | `1.0` | Frame sampling rate before pHash dedupe |
| `--hash-threshold` | `5` | Minimum pHash Hamming distance (`0–64`) to keep a frame |
| `--max-width` | `1280` | Max width of extracted candidate JPGs |
| `--chunk-mode` | `auto` | Time-window chunking: `auto`, `on`, or `off` |
| `--chunk-threshold-seconds` | `900.0` | Video duration triggering `auto` chunking |
| `--chunk-seconds` | `600.0` | Window length when chunking |
| `--chunk-overlap-seconds` | `20.0` | Overlap between adjacent windows |
| `--output-language` / `--language` | `en` | Output language: `en` or `es` |
| `--max-retries` | `2` | Retries after retryable OpenCode failures or model validation errors (programming errors are never retried) |
| `--max-workers` | `4` | Bounded worker pool for loose images, bundle pass 1 and time-window chunks |
| `--force-rechunk` | `False` | Ignore cached chunk/image/bundle results and regenerate |
| `--model` | `None` | Optional OpenCode model override |
| `--attach` / `--server` | `None` | URL of a running `opencode serve` instance |
| `--skip-prep` | `False` | Reuse cached `transcript.json` and `candidate_frames.json` (video only) |
| `--events-jsonl` | `False` | Emit structured progress events as JSON lines on stdout (human logs suppressed) |

---

## Headless core (for TUI / web UI)

The CLI is a thin wrapper over a headless core designed for Textual TUI and local web UI front ends:

- **Core modules** — `pipeline/video.py` owns video preparation/synthesis/validation/HTML; `pipeline/cli.py` holds the CLI parser and orchestration (`build_storyboard.py` is a thin backwards-compatible shim); `pipeline/config.py` defines the single `PipelineConfig` + canonical defaults shared by CLI, TUI and service; `pipeline/parallel.py` provides bounded ordered workers; `pipeline/workspace.py` owns kind-namespaced work dirs.
- **Errors & subprocesses** — `pipeline/errors.py` defines `FatalError` / `RetryableError` / `ValidationRepairError` (`OpenCodeError`, `OpenCodeTimeoutError`); `pipeline/opencode.py` runs OpenCode with `Popen`, a 600s default timeout, process-tree kill on timeout/cancel and UTF-8 JSONL-friendly output handling.
- **Textual TUI** — `pipeline/tui.py` + `python -m pipeline tui` provides Run/Jobs/Events/Outputs/Inbox/Wiki/Settings tabs over the same `PipelineConfig`, service requests, inbox processor, and event callbacks.
- **Inbox + wiki core** — `pipeline/inbox.py` implements discovery, content-hash state registry, exclusive run lock, domain routing, archiving and orchestration (`InboxRequest`, `process_inbox`, `discover_inbox_items`, `init_hub`, `classify_domain`); `pipeline/wiki.py` implements atomic note upserts, reciprocal `[[wikilinks]]` with a one-pass tag/token index, MOCs, storyboard backlink injection, and user-note protection (`WikiStore`); `pipeline/inbox_cli.py` backs `python -m pipeline inbox`.
- **Context + skills + bridges** — `pipeline/context.py` implements memory CRUD/sync (single load/save per wiki sync), `MEMORY.md`, capped `CONTEXT.md` rendering and `sync_domains`; `pipeline/skills.py` implements candidate detection, staging, `approve`/`reject` promotion and listing; `pipeline/bridges.py` renders/writes cross-tool adapter files; `pipeline/context_cli.py` backs `python -m pipeline context`.
- **Structured events** — `--events-jsonl` prints one JSON object per line with `event`, `ts`, and payload fields. `pipeline/events.py::EVENT_NAMES` is the canonical event vocabulary; every event is documented in the Event vocabulary table in [`pipeline/SCHEMA.md`](pipeline/SCHEMA.md) and a contract test keeps code and docs in sync. Repositories write UTF-8 JSONL (a Windows shell redirect `> events.jsonl` may use UTF-16LE; that is a shell artifact).
- **Service/job layer** — `pipeline/service.py` exposes `VideoJobRequest`, `ImageJobRequest`, `BundleJobRequest` (with `from_config`), `run_job`, `run_image_job`, `run_bundle_job`, plus `list_inputs`, `list_bundle_dirs`, `list_prepared_work`, `load_job_state`, `list_jobs`, and `job_events`. Each job persists state to `work/_jobs/<job_id>.json` and its event stream to `work/_jobs/<job_id>.events.jsonl`; pass a `threading.Event` as `cancel_event` to cancel between chunks/images/passes and kill an active OpenCode subprocess (completed caches remain for resume).
- **Normalized item schema** — `pipeline/schema.py` defines the versioned canonical item contract shared by video moments and image notes, plus the bundle document contract, with adapters (`normalized_item_from_moment`) and validation (`normalize_item`, `validate_bundle_response`). See [`pipeline/SCHEMA.md`](pipeline/SCHEMA.md).

```python
from pipeline.service import (
    BundleJobRequest, ImageJobRequest, VideoJobRequest,
    run_bundle_job, run_image_job, run_job, load_job_state, job_events,
)

# Video storyboard
video = VideoJobRequest(video_path=..., base_instructions=..., output_language="en")
result = run_job(video, emit=lambda event: print(event["event"]))
state = load_job_state(video.work_root, result["job_id"])
events = job_events(video.work_root, result["job_id"])

# Standalone image note
image = ImageJobRequest(image_path=..., base_instructions=..., output_language="en")
result = run_image_job(image)

# Topic image bundle
bundle_req = BundleJobRequest(
    bundle_dir=..., image_instructions=..., bundle_instructions=..., output_language="en"
)
result = run_bundle_job(bundle_req)
```

---

## Tests and CI

The repository includes an offline `unittest` suite covering time-window slicing, chunk cache invalidation, parsing/validation, merging, prompt construction, HTML/Markdown rendering, image metadata/EXIF/pHash dedupe, image extraction caching, two-pass bundle merge/source validation, content-based filename slugging/collision/rename cleanup, service jobs/cancellation, Textual TUI request building/queue/cancel/output/Inbox/Wiki/Context/Skills actions, inbox discovery/content-hash state/archive/routing/cancellation/locking, wiki upsert/wikilinks/MOCs/storyboard backlinks, M4 memory CRUD/auto-sync/context line caps, skill staging/approval/rejection, bridge templates, M5 KB publish translation/idempotency/conflicts/collisions, Phase 3 error taxonomy/subprocess timeout+cancel/bounded parallelism/work-dir namespacing/content-hash indexes, event-vocabulary doc-vs-code contracts, and pipeline orchestration. It needs no ffmpeg, Whisper model, or OpenCode server:

```powershell
python -m unittest discover -v
```

GitHub Actions runs the same suite on every push and pull request on both `ubuntu-latest` and `windows-latest` (`.github/workflows/tests.yml`), and Dependabot checks Python and GitHub Actions updates weekly.

---

## Prompt evolution and evaluation

The `prompts/` folder keeps the prompt history on purpose:

- `agent_v1.md` — initial moment extraction.
- `agent_v2.md` — deduplication, anti-narration, and stronger visual matching.
- `agent_final.md` — production video storyboard prompt: category constraints, visual-lag inspection, smart card merging, completeness/card-detail/sub-point rules, and output schema.
- `screenshot_final.md` — production screenshot/image note prompt: variable-length `items` list, anti-narration/anti-OCR-dump rules, tags/rationale, and trajectory.
- `bundle_final.md` — pass-2 bundle prompt: cross-source dedupe/merge, logical ordering, source-ref provenance, and unified guide schema.

`grade_helper.py` is an interactive terminal grader for reviewing a storyboard moment by moment and tracking correctness/duplication issues across runs. It writes `eval_run_<n>.json` and `eval_run_<n>.md` next to the video's work folder.

See [`USER_MANUAL.md`](USER_MANUAL.md) for detailed scenarios, auditing, and troubleshooting.

---

## Design system

The generated HTML uses the light **System Design** design system included in [`system-design/`](system-design/):

- Palette: white canvas, `#f5f5f5` surfaces, black foreground, `#8c8c8c` muted text, `#dbdbdb` hairlines, `#62d26f` primary accent, `#e8834d` link/secondary accent.
- Typography: JetBrains Mono, embedded in the output HTML so files render correctly offline.
- Layout: 8px spacing baseline, 8px radius, 1px borders.

---

## Repository layout

```text
video-storyboard-studio/
├── build_storyboard.py        # Thin backwards-compatible CLI shim (core in pipeline/)
├── prompts/
│   ├── agent_final.md         # Production video storyboard prompt
│   ├── screenshot_final.md    # Screenshot/image note prompt
│   ├── bundle_final.md        # Bundle pass-2 coherence/merge prompt
│   ├── agent_v1.md            # Prompt history
│   └── agent_v2.md
├── inbox/                     # Raw landing zone for `python -m pipeline inbox` (gitignored)
├── processed/                 # Archived raw inputs after successful inbox extraction (gitignored)
├── domains/                   # Obsidian-compatible per-domain wiki/ + storyboards/ (gitignored)
├── shared/CONTEXT_INDEX.md    # Global domain routing map (gitignored)
├── state.json                 # Idempotent inbox content-hash registry (gitignored)
├── pipeline/
│   ├── video.py               # Video core: prep, synthesis, validation, merging, HTML
│   ├── cli.py                 # CLI parser + orchestration into PipelineConfig
│   ├── config.py              # PipelineConfig + canonical defaults (CLI/TUI/service)
│   ├── events.py              # Reporter + EVENT_NAMES canonical event catalog
│   ├── errors.py              # Fatal/Retryable/ValidationRepair taxonomy + cancel helpers
│   ├── opencode.py            # Popen/timeout/kill OpenCode invocation + JSON extraction
│   ├── parallel.py            # Bounded ordered worker pool
│   ├── workspace.py           # Kind-namespaced work dirs (videos/images/bundles)
│   ├── service.py             # Video/image/bundle job requests + persistent state
│   ├── schema.py + SCHEMA.md  # Normalized item + bundle + wiki + job/state contracts
│   ├── images.py              # Image discovery, EXIF, resize, pHash dedupe, pass-1 extraction
│   ├── bundle.py              # Two-pass image bundle synthesis + validation/cache
│   ├── naming.py              # Title slugging, content-hash filename collision index
│   ├── render_md.py           # YAML frontmatter + Markdown renderers
│   ├── inbox.py + inbox_cli.py # M3 inbox processor, content-hash state, lock, routing, CLI
│   ├── wiki.py                # M3 Obsidian wiki: atomic notes, wikilinks, MOCs, storyboard links
│   ├── context.py + context_cli.py # M4 CONTEXT/MEMORY tiers, line cap, sync, CLI
│   ├── skills.py              # M4 candidate SKILL.md staging + human approve/reject
│   ├── bridges.py             # M4 OpenCode/Claude/Gemini/generic bridge templates
│   ├── kb_publish.py          # M5 explicit KB publish boundary (stubs + storyboards + assets)
│   ├── tui.py + __main__.py   # Textual TUI (`python -m pipeline tui` / `inbox` / `context` / `kb-publish`)
│   ├── prompts.py / render_md.py
├── system-design/             # Design tokens, font, component kit, brand assets
├── docs/screenshots/          # README screenshots (synthetic demo storyboard)
├── tests/                     # Offline unit/integration tests
├── .github/                   # CI workflow (Ubuntu + Windows) + Dependabot config
├── grade_helper.py            # Interactive evaluation grader
├── prep_inputs.py             # Preprocessing utility (shared audio/frame/transcript code)
├── serve_opencode.ps1         # Helper to start local OpenCode server
├── USER_MANUAL.md             # Detailed usage scenarios and troubleshooting
├── NEXT_PHASES_PLAN.md        # Roadmap: multi-domain wiki & AI context hub
├── ATTRIBUTION.md             # Third-party credits and notices
├── requirements.txt           # Python dependencies
├── LICENSE                    # MIT License
└── README.md
```

---

## Roadmap

This repository is evolving from a standalone video-to-storyboard generator into a multi-domain knowledge and AI context hub while keeping storyboards as a first-class artifact:

1. **M1 ✅** — Smart card merging and visual-coupling polish.
2. **M2 ✅** — Screenshot/image notes + two-pass image-folder bundle guides (Markdown; images-only bundles).
3. **M2.5 ✅** — Textual TUI v0.1 on top of the headless service/events layer (Run, Jobs/cancel, Events, Outputs, Settings).
4. **M3 ✅** — Periodic inbox processor + Obsidian-compatible wiki (`state.json`, domain routing, `[[wikilinks]]`, MOC indexes, bidirectional storyboard links, TUI Inbox/Wiki screens).
5. **M4 ✅** — Domain `CONTEXT.md` / `MEMORY.md` tiers, staged skill drafting with human review/promotion, cross-tool AI context bridges, and TUI Context/Skills review screens.
6. **M5 ✅** — Explicit KB publishing: hub wiki notes become KB `type: resource` stubs (`03-Resources/auto/`) and companion HTML storyboards (`library/generated/video-summaries/`), with the hub remaining local-only.
7. **Next** — Optional local web UI / richer review workflows over the same headless service/context/skills layer.

Full details: [`NEXT_PHASES_PLAN.md`](NEXT_PHASES_PLAN.md).

---

## Notes

- Local artifacts (`work/`, `output/`, `videos/`, `videos_*/`, `raw_sources/`, screenshots, `inbox/`, `processed/`, `domains/`, `shared/`, `state.json`) are intentionally ignored by Git — they are large and may contain copyrighted or personal content.
- Video processing needs ffmpeg + faster-whisper; image/bundle processing needs only Pillow/ImageHash/OpenCode (no ffmpeg/Whisper). Both need a working OpenCode setup for synthesis; `python -m pipeline inbox` reuses those extractors and adds deterministic Markdown wiki synthesis, memory/context/skill staging, and bridge generation (no extra model call for wiki linking, memory sync, or skill drafting).
- M2 bundles are images-only; mixed video+image bundles are deferred. Captured image notes/bundles are Markdown only (HTML bundle output is deferred).
- Example commands are shown for Windows PowerShell; the Python pipeline itself is cross-platform.

---

## Credits & Attribution

- **System Design** design system — the `system-design/` folder and generated HTML styling derive from [designed-to-scale.vercel.app](https://designed-to-scale.vercel.app/#/latency-throughput/1). Credit and all rights for the original design/brand assets remain with its creators; the repository's MIT license covers the original pipeline code, not these third-party assets.
- **GraphQL Explained in 100 Seconds** by [Fireship](https://www.youtube.com/@Fireship) — [youtube.com/watch?v=eIQh02xuVw4](https://www.youtube.com/watch?v=eIQh02xuVw4) — used as an early end-to-end test/validation video during development. The README screenshots are generated from a synthetic demo storyboard, not from this video's frames.
- **JetBrains Mono** — embedded in generated storyboards under the [SIL Open Font License 1.1](https://www.jetbrains.com/lp/mono/).

See [`ATTRIBUTION.md`](ATTRIBUTION.md) for the full notices and runtime dependency credits.

---

## License

MIT — see [LICENSE](LICENSE). Third-party assets and dependencies are credited in [`ATTRIBUTION.md`](ATTRIBUTION.md).
