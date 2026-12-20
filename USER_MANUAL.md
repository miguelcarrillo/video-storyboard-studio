# Storyboard Generator — User Manual (v1.0)

## 1. Overview & Architecture

The **Storyboard Generator** converts technical videos into clean, non-redundant two-column HTML storyboards alongside structured JSON and audit trajectory logs.

### Hybrid Pipeline Division of Responsibilities

* **Deterministic Python (`build_storyboard.py`):**
  * Extracts mono 16 kHz WAV audio via `ffmpeg`.
  * Samples candidate frames at a configurable FPS, downscales them, and deduplicates near-identical frames using perceptual hashing (`pHash`).
  * Transcribes spoken audio locally via `faster-whisper`.
  * Slices long videos into overlapping time windows when needed, caches each window with a prompt/language/model/input fingerprint, deduplicates boundary moments, validates schema/frame references, and renders final HTML and `trajectory.md` locally.
* **Agentic Synthesis (`opencode run` + `prompts/agent_final.md`):**
  * Filters out intros, outros, and off-topic filler.
  * Selects substantive technical moments (`Concept`, `Definition`, `Process/Workflow`, `Instructions`, `Pitfall`, `Comparison`, `Reference/Bibliography`, `Diagram`).
  * Matches frames with awareness of `+2s` to `+4s` visual-reveal lag after speech starts.
  * Generalizes titles around underlying concepts/patterns (never specific example entities) and writes concise `speech_summary` takeaways with zero visual narration.
  * Merges closely coupled beats that share a largely unchanged primary visual into one card with a generalized title, combined takeaway, optional `sub_points` bullets, a representative frame, and a timestamp range.

### Generated HTML Output

* Light **System Design** design system from `system-design/` with embedded JetBrains Mono font (renders offline).
* Title-first card hierarchy: card title, then compact metadata row (category pill, timestamp/range, card index), then summary and optional bullet sub-points.
* No large overview/description block beneath the page title; `overall_summary` stays in `storyboard.json`.
* **Hide images / Show images** toolbar toggle collapses visuals into a single-column pure-text flow.
* **Print / Save PDF** button with print-specific styles.
* Localized interface and category labels when `--output-language es` is selected.

---

## 2. Workspace Directory Layout

```text
video-storyboard-studio/
├── raw_sources/                 # Original downloaded videos (untouched archive)
├── videos/                      # Active input folder processed by build_storyboard.py
├── excluded/                    # Files listed here are logged as ignored in trajectory
├── prompts/
│   └── agent_final.md           # Production prompt rules for OpenCode JSON output
├── system-design/               # Design tokens, embedded font, component kit
├── pipeline/                    # Headless core: events, job service, normalized schema
├── work/
│   └── <video_stem>/
│       ├── audio.wav            # Extracted 16kHz mono audio
│       ├── transcript.json      # Timestamped Whisper segments
│       ├── candidate_frames.json# Metadata for deduplicated candidate frames
│       ├── frames/              # Deduplicated JPG frames referenced by HTML
│       ├── chunks/              # Cached per-window JSON + .meta.json fingerprints
│       ├── storyboard.json      # Validated structured storyboard output
│       ├── trajectory.json      # Machine-readable decision & uncertainty log
│       ├── trajectory.md        # Human-readable audit log
│       └── raw_attempt_*.txt    # Raw OpenCode responses for debugging
├── output/
│   └── <video_stem>.html        # Final clean two-column interactive storyboard
├── build_storyboard.py          # Main end-to-end hybrid pipeline script
├── serve_opencode.ps1           # Helper to run persistent local OpenCode server
├── grade_helper.py              # Evaluation grading CLI helper
├── prep_inputs.py               # Shared preprocessing utility (audio/frames/transcript)
├── run_agent.py                 # Legacy direct-write OpenCode agent runner
├── tests/                       # Offline unit/integration tests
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

The offline test suite needs no ffmpeg, Whisper model, or OpenCode server:

```powershell
python -m unittest discover -v
```

---

## 5. CLI Reference (`build_storyboard.py`)

| Flag | Default | Purpose |
| :--- | :--- | :--- |
| `--videos-dir` | `videos` | Directory containing input video files |
| `--excluded-dir` | `excluded` | Directory of ignored files recorded in trajectory logs |
| `--work-dir` | `work` | Working directory for audio, frames, transcripts, chunks, JSONs |
| `--output-dir` | `output` | Output directory for rendered `.html` storyboards |
| `--prompt-file` | `prompts/agent_final.md` | Prompt instruction file passed to OpenCode |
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
| `--force-rechunk` | `False` | Ignore cached chunk JSON/meta and regenerate every window |
| `--model` | `None` | Optional OpenCode model override |
| `--attach` / `--server` | `None` | URL of running `opencode serve` instance (e.g., `http://127.0.0.1:4096`) |
| `--skip-prep` | `False` | Reuse existing `transcript.json` and `candidate_frames.json` |
| `--events-jsonl` | `False` | Emit structured progress events as JSON lines on stdout (human logs suppressed) |

---

## 5b. Headless Core, Job Service & Structured Events

For UI integrations (future Textual TUI / local web UI), the same pipeline is available without parsing human log text:

* **`--events-jsonl`** prints one JSON object per line on stdout with `event`, `ts`, and fields such as `video_file`, `chunk`, `attempt`, `moments`, `html_path`, `error`. Lifecycle events include `run_started`, `prep_reused`/`prep_started`/`prep_completed`, `single_shot_attempt`/`single_shot_completed`/`single_shot_failed`, `chunk_plan`, `chunk_reused`/`chunk_cache_stale`/`chunk_attempt`/`chunk_attempt_failed`/`chunk_completed`, `fallback_to_chunking`, `artifacts_written`, `run_completed`, `run_cancelled`, and `run_failed`.
* **`pipeline/service.py`** exposes `VideoJobRequest`, `run_job`/`run_video`, `list_inputs`, `list_prepared_work`, `job_status`, `list_jobs`, `job_events`, and `cancel_event` support (threading.Event, checked between chunks/attempts; completed chunk caches remain resumable). Job state is stored in `work/_jobs/<job_id>.json` and event history in `work/_jobs/<job_id>.events.jsonl`.
* **`pipeline/schema.py`** defines the versioned normalized item contract shared by video moments and future image/screenshot notes (`kind`, `source`, `summary`, `sub_points`, `timestamp`, `seconds`, `captured_at`, `asset`, `language`, `tags`, ...). See `pipeline/SCHEMA.md`.

---

## 6. Troubleshooting Quick Reference

* **`ModuleNotFoundError: No module named 'imagehash'`:** You launched the script with a Python that is not the project virtual environment. Use `.\.venv\Scripts\python.exe build_storyboard.py ...` or activate `.venv` first.
* **`FileNotFoundError` in `grade_helper.py`:** `build_storyboard.py` names `work\<stem>` after the exact video filename without extension. Check folder names via `Get-ChildItem .\work -Directory | Select-Object -ExpandProperty Name` and pass `--video-stem` in quotes.
* **`UnauthorizedError: Authentication required` with `--attach`:** Export `$env:OPENCODE_PASSWORD` in the same PowerShell session before running `build_storyboard.py`, or omit `--attach` to run standalone.
* **Too many or too few candidate frames:** Inspect `work\<stem>\candidate_frames.json`. Increase `--hash-threshold` (e.g., `7`–`9`) or lower `--sample-fps` (e.g., `0.5`) if near-duplicate frames flood the folder; lower `--hash-threshold` (`3`–`4`) if fast slide transitions are missed.
* **Chunk cache confusion:** Check `work\<stem>\chunks\*.meta.json` for the fingerprint, language, model, and window each chunk was generated with. Use `--force-rechunk` to rebuild from scratch.
* **Paths with special characters / line continuation in PowerShell:** Use the backtick `` ` `` only at the end of a line as a line-continuation character, and quote URLs such as `--attach "http://127.0.0.1:4096"`.
