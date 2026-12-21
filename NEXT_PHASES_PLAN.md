# Next Phases Roadmap — Multi-Domain Knowledge, Wiki & Cross-Tool AI Context

## 1. Vision & Core Principles

The project evolves from a standalone **video-to-storyboard generator** into a **multi-domain personal knowledge and AI context engine** that keeps visual storyboards as a first-class artifact while building a living Obsidian-compatible Markdown wiki and portable AI context across all your domains (e.g., backend engineering, digital business, faceless video production).

### Non-Negotiable Design Principles
1. **Storyboards Remain First-Class:** Videos with rich visual state (diagrams, UI walkthroughs, code evolution) continue to produce clean two-column HTML storyboards, linked bidirectionally with text notes.
2. **Capture First, Structure Later ("Dump-First" Inbox):** Raw captures (videos, screenshots, topic subfolders) drop into an inbox with minimal friction and are distilled periodically into linked atomic notes.
3. **Zero Bloat & Zero Visual Narration:** Every extraction—whether from video or screenshot—distills underlying concepts, patterns, steps, pitfalls, and comparisons without repeating raw UI text or describing visible layouts.
4. **Domain Isolation + Cross-Tool Portability:** Knowledge, memory, and skills are partitioned by domain (`domains/<domain>/`) in plain Markdown/JSON files so any AI tool (CLI agents, chat interfaces, IDE workflows) can load relevant, safe context without cross-domain noise.

---

## 2. Target Architecture Overview

```text
knowledge-hub/
├── inbox/                           # Raw landing zone (videos, screenshots, topic subfolders)
│   └── <domain_or_unclassified>/
├── processed/                       # Archived raw inputs after successful extraction
├── domains/
│   ├── backend-development/
│   │   ├── CONTEXT.md               # Hot entrypoint: current stack, goals, active focus
│   │   ├── MEMORY.md                # Decisions, ruled-out approaches, validated lessons
│   │   ├── wiki/                    # Atomic Obsidian Markdown notes with [[wikilinks]]
│   │   ├── storyboards/             # Rendered HTML storyboards + linked assets
│   │   └── skills/                  # Domain-specific agent playbooks/procedures
│   ├── digital-business/
│   │   └── ...
│   └── video-production/
│       └── ...
├── shared/
│   ├── CONTEXT_INDEX.md             # Global routing map across domains
│   ├── skills/                      # Universal extraction & workflow skills
│   └── _staging_skills/             # Agent-proposed skills awaiting human review
└── pipeline/                        # Extraction, batching, wiki synthesis & state scripts
```

---

## 3. Phased Implementation Plan

### Phase 1: Storyboard Polish — Smart Card Merging for Visually Coupled Beats (✅ Completed in v1.0.0)
**Goal:** Eliminate adjacent near-duplicate cards when the visual frame barely changes while narration unpacks a tightly coupled sub-point.

* **Delivered:**
  * `prompts/agent_final.md` includes explicit **visual-coupling merge rules**: consecutive moments sharing a largely unchanged primary visual and tightly coupled sub-points merge into one card with a generalized heading, concise combined takeaway, chosen representative frame, and timestamp range (e.g., `01:27–01:32` with `seconds` as the primary/start timestamp).
  * `build_storyboard.py` supports timestamp ranges (in `timestamp` or via `end_timestamp`/`end_seconds`), optional bullet lists in `sub_points` (with `sections` accepted as an alias), and renders them in the left column. Note: the earlier working names `time_range` / `key_points` are normalized to this canonical schema.
  * HTML output refined with the System Design design system, collapsible images, title-first card hierarchy, `--output-language en|es`, and chunk cache invalidation.
* **Exit Criteria:** Visually coupled moments (such as multi-part annotations over the same code/diagram slide) render as single well-proportioned cards without losing important steps.

---

### Pre-M2 Foundation (✅ Completed after v1.0.0)
* **Headless core package (`pipeline/`):**
  * `pipeline/events.py` — structured progress events + human/JSONL reporter.
  * `pipeline/service.py` — `VideoJobRequest`, `run_job`/`run_video`, `list_inputs`, `list_prepared_work`, persistent job state (`work/_jobs/<job_id>.json`), event history (`.events.jsonl`), and cooperative `cancel_event` cancellation between chunks.
  * `build_storyboard.py --events-jsonl` — CLI structured event stream for UI adapters.
* **Normalized item schema (`pipeline/schema.py` + `pipeline/SCHEMA.md`):** canonical versioned contract (`kind`, `source`, `category`, `title`, `summary`, `sub_points`, `timestamp`, `seconds`, `captured_at`, `asset`, `transcript_excerpt`, `selection_rationale`, `language`, `tags`) shared by video moments and M2 image notes, with adapters and validation.
* **Offline tests & CI** cover schema, events, service jobs/cancellation, cache fingerprints, rendering, prompts, and merge logic.

---

### Phase 2: Screenshot & Image Extraction + Subfolder Batch Bundling (✅ Completed in M2)
**Goal:** Extend the pipeline beyond video to process standalone screenshots and topic folders into clean, deduplicated Markdown notes and guides.

* **Delivered:**
  * **Image / Screenshot Mode (`--inputs-dir`, `--input-type auto|video|image`):**
    * Image discovery (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`), EXIF `DateTimeOriginal` → `captured_at` with file-mtime fallback, orientation-corrected/downscaled working copies (`--max-width`), perceptual-hash (`pHash`) deduplication of accidental duplicates.
    * Multimodal vision extraction via OpenCode using `prompts/screenshot_final.md` with anti-narration/anti-OCR-chrome rules and a variable-length `items` list (simple images → 1 item; dense/composite images → multiple atomic items).
    * Validation/normalization into `image_note` items (`pipeline/schema.py`), cached under `work/<stem>/items/<slug>/` (`result.json`, `meta.json`, `image.jpg`, raw attempts) with fingerprints covering prompt/language/model/image bytes/max-width.
    * Clean per-image Markdown with YAML frontmatter (`source`, `captured_at`, `category`, optional `categories`, `tags`, `kind`, `schema_version`, `generated_by`). Output filenames default to generated-title slugs (`--filename-mode content`, `--slug-max-length 80`), with `--filename-mode source` restoring source stems; `work/_outputs.json` tracks ownership/collisions and safe rename cleanup. Video HTML remains source-stem based.
  * **Subfolder Batch Mode (`--batch-mode per-file|bundle`, default `per-file`):**
    * Decisions locked in: each immediate subfolder of `--inputs-dir` is one bundle; loose top-level images remain individual notes; loose top-level videos keep the existing HTML storyboard flow; M2 bundles are images-only and Markdown-only (mixed clips and HTML bundles deferred).
    * Two-pass synthesis:
      1. *Pass 1:* per-image normalized items (reusing the same cache as standalone mode).
      2. *Pass 2:* `prompts/bundle_final.md` merges overlapping points, keeps unique points, orders logically (Concept/Definition → Process/Workflow/Instructions → Comparison → Pitfalls → References/Diagrams), and requires valid `source_refs` against actual filenames. Unknown refs trigger repair retries; pass-2 output cached in `bundle_result.json` + `bundle_meta.json`.
    * Output `output/<subfolder-name>.md` with frontmatter (`title`, `sources`, `categories`, `tags`, `kind: "bundle"`, `schema_version`, `generated_by`), category sections in logical order, merged items with source lines, plus `work/<bundle>/bundle.json`, `items_pass1.json`, `trajectory.json|md`.
    * Video files inside bundle subfolders are ignored with logged `bundle_unsupported_input` warnings in M2.
  * **Headless integration:** `--events-jsonl` image/bundle events; service requests/jobs `ImageJobRequest`/`run_image_job` + `BundleJobRequest`/`run_bundle_job`; `pipeline/SCHEMA.md` updated with `image_note` and bundle contracts; offline tests cover images, bundles, caches, cancellation, validation; CI updated.
* **Exit Criteria:** Dropping a folder of screenshots/topic subfolders produces individual notes for loose images and one coherent, deduplicated Markdown guide per subfolder with zero redundant sections. (Mixed video+image bundles deferred post-M2.)

---

### Phase 2.5: Textual TUI v0.1 (✅ Completed)
**Goal:** Add a thin Textual TUI on top of the existing `pipeline/service.py` + `pipeline/events.py` headless layer.

* **Delivered:**
  * `python -m pipeline tui` (`pipeline/tui.py` + `pipeline/__main__.py`) built on Textual 8.2.8.
  * Tabs: **Run** (video / single image note / image bundle folder → add to queue), **Jobs** (queue table, active progress bar, cancel active job via `cancel_event`, open selected output, refresh from persisted `work/_jobs/` history), **Events** (live structured event log), **Outputs** (HTML/Markdown browser + open in default app), **Settings** (all main CLI flags/paths/prompts).
  * TUI builds `VideoJobRequest` / `ImageJobRequest` / `BundleJobRequest` and calls the service layer with `quiet=True`; no pipeline logic lives in the TUI. Background worker processes jobs sequentially; cancellation leaves caches resumable.
  * `Reporter`/service gained `quiet` mode (suppresses stdout while still delivering callbacks/JSONL events); headless pilot tests cover mounting, request building, queueing/completion, cancel-and-continue, persisted jobs, outputs/open actions, event log, and CLI usage.
* **Later additions:** M3 adds Inbox/Wiki/Review screens; M4 adds memory/skill approval screens; local web UI comes after M3–M4.

---

### Phase 3: Periodic Inbox Processor & Obsidian-Compatible Wiki (✅ Completed in M3)
**Goal:** Automate periodic ingestion from `inbox/` into an interlinked Obsidian vault while keeping visual storyboards accessible alongside text notes.

* **Delivered:**
  * **Idempotent State Registry (`state.json`):** Tracks SHA-256 file hashes / deterministic bundle-tree hashes, source paths, resolved domains, produced wiki note titles, storyboards, processed paths and hidden run logs. Unchanged completed items are skipped (no duplicate notes); modified items are reprocessed and update existing generated notes in place; `--force` overrides skipping.
  * **Inbox discovery, routing and archiving:** `pipeline/inbox.py` discovers explicit domain folders (`inbox/<domain>/...`), loose files and bundle folders. Unclassified/root items are auto-classified using domain names/descriptions/keywords in `shared/CONTEXT_INDEX.md` (filename, then extracted titles/summary/tags) with configurable fallback (`--default-domain`). Successful inputs are archived to `processed/<domain>/...` with relative paths preserved and collision-safe `-<hash8>` suffixes; byte-identical re-drops are deduplicated; `--no-archive` keeps inputs in place.
  * **Wiki Synthesis & `[[Wikilink]]` Linking (`pipeline/wiki.py`):**
    * Extracted video moments, image-note items and bundle items map into atomic notes under `domains/<domain>/wiki/<Note Title>.md` with YAML frontmatter (`title`, `kind: wiki_note`, `domain`, `category`, `tags`, `summary`, `sources`, `storyboards`, `schema_version`, `generated_by`, `updated_at`) and `## Key Points` / `## Related` / `## Sources`.
    * Generated note filenames equal sanitized titles so Obsidian resolves `[[Note Title]]` without aliases. Same-title updates union tags, key points, sources and storyboards; colliding user-authored notes are preserved and generated notes get numbered titles.
    * Valid reciprocal `[[wikilinks]]` are injected among notes in the same domain using shared tags + title-token overlap; external notes are never rewritten but can be link targets.
    * Lightweight Map of Content (`MOC - <tag>.md`) indexes are generated/updated when a topic tag reaches `--moc-min-notes` (default 5) generated notes and excluded from note counts/linking.
  * **Bidirectional Storyboards:** Inbox videos render companion `domains/<domain>/storyboards/<stem>.html` with frames under `storyboards/assets/<stem>/`; wiki notes embed `[Open Visual Storyboard](../storyboards/<stem>.html)` and companion HTML gets a `#wiki-links` backlink section.
  * **Hidden Provenance:** Extraction `trajectory.json`, `events.jsonl` and `run.json` (plus per-item working artifacts) live under `work/_logs/<item>/`, keeping the Obsidian vault clean; inbox `--events-jsonl` wraps extraction events with `item` and emits inbox lifecycle/routing/wiki/sync events.
  * **CLI + TUI:** `python -m pipeline inbox` (`pipeline/inbox_cli.py`; `--init`, `--dry-run`, `--force`, `--no-archive`, `--moc-min-notes`, extraction flags, `--events-jsonl`) and new TUI **Inbox** (scan/process/cancel/open hub) and **Wiki** (domain filter, notes/MOC table, Markdown preview, open note) screens over the same shared job queue; Settings gained hub/inbox/wiki paths and MOC threshold/archive/force controls.
  * **Tests:** Offline coverage for context-index parsing/routing, discovery, idempotent state skip/update, archive/no-archive/failure-retry/cancellation, video storyboard bidirectional links, real image+bundle adapter integration, wiki note upsert/merge/user-note protection, reciprocal/valid wikilinks, MOC threshold/idempotence, storyboard backlinks, CLI init/help, and TUI Inbox/Wiki screens.
* **Exit Criteria:** Dropping raw captures into `inbox/` and running the processor updates existing wiki notes, creates linked new notes, links companion storyboards, and leaves zero duplicate entries on re-runs. (Met; verified by offline tests.)

---

### Phase 4: Co-Evolving Agent Memory, Reusable Skills & Cross-Tool AI Context (✅ Completed in M4)
**Goal:** Enable the extraction pipeline to maintain compact, trustworthy domain context, decision memory, and candidate skills usable across any CLI agent, chat model, or coding workflow.

* **Delivered:**
  * **Tiered Domain Context (`CONTEXT.md` + `MEMORY.md` + `memory.json`, `pipeline/context.py`):**
    * `CONTEXT.md` is the strict, line-capped hot entrypoint (default 240, hard ceiling 250 lines) with Current Baseline, Active Goals & Experiments, Rules & Guardrails (Pitfall wiki links), Ruled-Out Approaches, Active Skills, Staged Skills (explicitly unapproved), Key Wiki Notes (`[[wikilinks]]`), Companion Storyboards, and Related Files. Truncation adds an explicit pointer to `wiki/`, `MEMORY.md`, and `skills/`; unchanged content preserves `updated_at` and is not rewritten.
    * `memory.json` is canonical structured memory with `baseline` (Validated Baseline), `experiments` (Active Experiments), and `ruled_out` (Ruled-Out Approaches); `MEMORY.md` is a readable mirror. CLI `memory add/list/remove` manages entries with titles, details, sources, tags, and timestamps; same-title updates merge sources/tags non-destructively.
    * Auto memory entries derive from wiki notes with memory-ish tags (`baseline/validated/standard/decision/stack/architecture/best-practice/recommended/adopt`, `experiment/experimental/active-experiment/poc/prototype/trial/spike`, `ruled-out/rejected/avoid/anti-pattern/deprecated/do-not-use`), move sections when tags change, and are marked `*(auto)*`.
  * **Candidate Skill Drafting (`pipeline/skills.py`):**
    * Recurring procedural patterns — wiki notes in `Process/Workflow` or `Instructions` sharing a non-generic topical tag or title token across **≥2 distinct raw capture sources** — are drafted into modular `domains/<domain>/skills/_staging/<slug>/SKILL.md` files with description, numbered procedure, related wiki links, guardrail pitfalls, sources, and review commands.
    * Staging is idempotent (timestamps preserved on unchanged content; updates in place when notes change). Nothing is activated automatically.
    * Explicit human approval/rejection: `skills approve` promotes to `domains/<domain>/skills/<slug>/SKILL.md` (`status: active`, `approved_by: human`, `approved_at`, active body); `skills reject` moves to `skills/_rejected/<slug>/SKILL.md` (`status: rejected`, reason). Active/rejected slugs are never re-staged.
  * **Cross-Tool Bridges (`pipeline/bridges.py`):**
    * `shared/adapters/` receives thin templates: `AGENTS.md` (OpenCode/generic coding agents), `CLAUDE.md`, `GEMINI.md`, `AGENT_CONTEXT.md`, and `README.md`.
    * Templates point tools to `shared/CONTEXT_INDEX.md`, active domain `CONTEXT.md` + `MEMORY.md`, wiki links/storyboards, and approved skills; they mark `_staging` skills as unapproved and define safe rules (consult baseline/ruled-out before proposing alternatives, frame alternatives as Active Experiments, record settled decisions with `context memory add`). `context bridge` renders a concrete file for a domain/target/output path.
  * **CLI + Inbox + TUI:**
    * `python -m pipeline context` (`pipeline/context_cli.py`: `init`, `sync`, `memory add/list/remove`, `skills list/sync/approve/reject`, `bridge`, `bridges`).
    * Successful `python -m pipeline inbox` passes auto-refresh memory/context/skills for existing domains and emit `context_synced` events; `inbox --init` also writes bridge templates.
    * New TUI **Context** tab (domain + CONTEXT.md/MEMORY.md selection, Sync Context, preview, open selected doc) and **Skills** tab (staged/active/rejected table, preview, Approve/Promote, Reject, Open SKILL.md) share hub path settings and the existing `CONTEXT.md` line-cap setting.
  * **Tests:** Offline coverage for memory CRUD/aliases/auto-sync/idempotence, context rendering/line caps/storyboards/skills pointers, skill detection (tags + title-token fallback, source threshold, idempotent update), approval/rejection/no-restage, bridge rendering/templates, context CLI, inbox auto-sync/staging, and TUI Context/Skills review flows.
* **Exit Criteria:** Starting a session in any external AI CLI or chat tool with a domain's `CONTEXT.md` immediately grounds the assistant in your current baseline, prior experiments, and linked wiki notes without manual re-explanation. (Met; enforced by `CONTEXT.md` templates, bridge adapters, and offline tests.)

---

## 4. Recommended Execution Order & Milestones

| Milestone | Scope | Primary Outcome |
| :--- | :--- | :--- |
| **M1 ✅** | Card-merging update in `agent_final.md` + `build_storyboard.py` (completed, tagged v1.0.0) | Cleaner visual pacing on dense tutorials |
| **M2 ✅** | Screenshot/image notes + subfolder `--batch-mode bundle` two-pass Markdown guides (images-only in M2) | Turn screenshot sets/topic folders into clean, deduplicated notes and guides |
| **M2.5 ✅** | Textual TUI v0.1 over `pipeline/service.py` + `pipeline/events.py` | Local job runner/queue/log UI for video, image and bundle jobs |
| **M3 ✅** | `inbox/` watcher/runner + state tracking + Obsidian `[[wikilink]]` writer + TUI Inbox/Wiki screens | Automated personal wiki with bidirectional storyboard links |
| **M4 ✅** | Domain `CONTEXT.md` / `MEMORY.md` updater + staged skill generator + bridge templates + TUI Context/Skills review screens | Cross-tool AI memory & reusable skills across all projects |
| **Next** | Optional local web UI / richer review workflows over the service + inbox + context/skills layer | Browser-based queue/wiki/context review |
