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

### Phase 2: Screenshot & Image Extraction + Subfolder Batch Bundling
**Goal:** Extend the pipeline beyond video to process standalone screenshots and topic subfolders into clean, text-only Markdown notes—or unified multi-file bundles.

* **Key Deliverables:**
  * **Image / Screenshot Mode (`--input-type image` / auto-detect):**
    * Perceptual hash (`pHash`) deduplication across screenshot sets to drop accidental double-captures.
    * Multimodal vision extraction via OpenCode using anti-narration rules: extract actionable instructions, workflows, concepts, pitfalls, or comparisons rather than OCR-dumping UI chrome.
    * Output clean, structured Markdown (`.md`) with YAML frontmatter (`source`, `captured_at`, `category`, `tags`).
  * **Subfolder Batch Mode (`--batch-mode bundle` vs. `per-file`):**
    * Two-pass synthesis for folders representing a single topic or study session:
      1. *Pass 1 (Per-item extraction):* Extract normalized items from each screenshot or clip in the subfolder.
      2. *Pass 2 (Coherence & deduplication pass):* Merge overlapping points across files, order logically (Concept → Process/Setup → Trade-offs/Pitfalls), and output either a single unified `.md` note or a single `.html` storyboard.
* **Exit Criteria:** Dropping a folder of 10–20 screenshots or mixed clips produces one coherent, deduplicated Markdown guide (or HTML storyboard) with zero redundant sections.

---

### Phase 3: Periodic Inbox Processor & Obsidian-Compatible Wiki
**Goal:** Automate periodic ingestion from `inbox/` into an interlinked Obsidian vault while keeping visual storyboards accessible alongside text notes.

* **Key Deliverables:**
  * **Idempotent State Registry (`state.json`):** Track SHA-256 content hashes and source paths so periodic runs (manual or scheduled via Windows Task Scheduler) process only new or modified inbox items and archive completed inputs to `processed/`.
  * **Domain Routing:** Route items by inbox subfolder (`inbox/backend-development/...`) or auto-classify unclassified items using `shared/CONTEXT_INDEX.md`.
  * **Wiki Synthesis & `[[Wikilink]]` Linking:**
    * Map extracted takeaways into atomic topic notes under `domains/<domain>/wiki/`.
    * Inject valid `[[Note Title]]` links to existing notes in the same domain and generate lightweight Map of Content (MOC) index notes when a topic accumulates ≥5 notes.
    * Embed bidirectional links between wiki notes and companion HTML storyboards (`[Open Visual Storyboard](../storyboards/<stem>.html)`).
  * **Hidden Provenance:** Keep `trajectory.json` and run logs in `work/_logs/` so the Obsidian vault stays clean and distraction-free.
* **Exit Criteria:** Dropping raw captures into `inbox/` and running the processor updates existing wiki notes, creates linked new notes, links companion storyboards, and leaves zero duplicate entries on re-runs.

---

### Phase 4: Co-Evolving Agent Memory, Reusable Skills & Cross-Tool AI Context
**Goal:** Enable the extraction pipeline to maintain compact, trustworthy domain context, decision memory, and candidate skills usable across any CLI agent, chat model, or coding workflow.

* **Key Deliverables:**
  * **Tiered Domain Context (`CONTEXT.md` + `MEMORY.md`):**
    * Keep `CONTEXT.md` strictly capped (~150–250 lines) as a "hot" entrypoint containing the domain's current baseline stack, active goals, rules, and pointers to key wiki notes.
    * Maintain `MEMORY.md` (or structured `memory.json`) separating **Validated Baseline** from **Active Experiments** and **Ruled-Out Approaches** (e.g., tools/stacks tested and rejected, with reasons).
  * **Candidate Skill Drafting (`_staging_skills/`):**
    * When recurring procedural patterns appear across ≥2 sources (e.g., a repeatable deployment checklist, debugging workflow, or animation pipeline), draft a modular `SKILL.md` into `shared/_staging_skills/` or `domains/<domain>/skills/_staging/`.
    * Require lightweight human approval/promotion before a staged skill becomes active, preventing noisy extractions from polluting future agent behavior.
  * **Cross-Tool Bridges:**
    * Provide thin adapter templates so different tools (OpenCode, Claude/Gemini CLIs, coding agents) read `shared/CONTEXT_INDEX.md` and the active domain's `CONTEXT.md` on startup—allowing queries like *"let's test an alternative stack or workflow"* to operate safely against your established baseline.
* **Exit Criteria:** Starting a session in any external AI CLI or chat tool with a domain's `CONTEXT.md` immediately grounds the assistant in your current baseline, prior experiments, and linked wiki notes without manual re-explanation.

---

## 4. Recommended Execution Order & Milestones

| Milestone | Scope | Primary Outcome |
| :--- | :--- | :--- |
| **M1 ✅** | Card-merging update in `agent_final.md` + `build_storyboard.py` (completed, tagged v1.0.0) | Cleaner visual pacing on dense tutorials |
| **M2** | Screenshot extraction + subfolder `--batch-mode bundle` (`md` / `html`) | Turn screenshot dumps into single coherent guides |
| **M3** | `inbox/` watcher/runner + state tracking + Obsidian `[[wikilink]]` writer | Automated personal wiki with bidirectional storyboard links |
| **M4** | Domain `CONTEXT.md` / `MEMORY.md` updater + staged skill generator | Cross-tool AI memory & reusable skills across all projects |
