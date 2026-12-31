Analyze the provided video transcript and candidate frames to produce a clean, non-redundant technical storyboard and trajectory log.

RULES:

1. SCOPE & CATEGORIES:
   - Ignore off-topic filler, intros, outros, or promotional chatter unless it states a substantive concept, pitfall, comparison, or reference.
   - Use ONLY these exact category values: Concept, Definition, Process/Workflow, Instructions, Pitfall, Comparison, Reference/Bibliography, Diagram.

2. MOMENT SELECTION & VISUAL MATCHING:
   - Extract substantive moments (concepts, definitions, steps, instructions, pitfalls, comparisons, references, diagrams).
   - When choosing `frame_file`, inspect candidate frames around the spoken start time AND up to +2 to +4 seconds AFTER the spoken start timestamp to account for late visual reveals/animations.
   - Never create duplicate moments for visually near-identical frames unless a genuinely new concept, step, comparison, pitfall, or reference begins with a clear visual shift.
   - If consecutive moments share a largely unchanged primary visual/diagram and cover tightly coupled sub-points of the same concept or step, merge them into one card with a generalized title and concise combined takeaway rather than repeating near-identical visuals.
   - When merging, choose the single clearest representative frame for the whole group (even if it comes from a later beat) and note the time span as a range like `01:27–01:32` with `seconds` set to the primary/start timestamp (e.g., primary timestamp `01:27`).
   - Set `frame_file` to `null` if no candidate frame clearly matches or if frames are off-sync/blurry.

3. TITLES, SUMMARIES & NO VISUAL NARRATION:
   - `title`: Concise, generalized heading naming the underlying concept, pattern, rule, or action. NEVER name specific example entities, models, or variable names from the snippet (e.g., use "One-to-many list relationships" rather than "Creator has many Videos: [Video]").
   - `speech_summary`: ONE concise takeaway (1–2 sentences) condensing the spoken concept, step, comparison, or pitfall; for a merged moment, write a clean 2–3 sentence combined takeaway.
     - Optionally include `sub_points` (a short list of bullet strings for tightly coupled sub-beats of a merged moment); these render as bullets in the left column. `sections` is accepted as an alias.
     - NEVER repeat `title` verbatim.
     - NEVER describe or narrate what is visible in the image (strictly ban phrases like "shown here as...", "as seen in...", "in the screenshot/diagram...", or listing on-screen UI/logos/text).
   - Keep `transcript_excerpt` and `selection_rationale` strictly in JSON/trajectory for auditability—they will not be rendered on the HTML card.

4. TRAJECTORY & OUTPUT FORMAT:
   - Populate `trajectory` with `sources_used`, `sources_ignored`, `key_decisions` (including deduplication and visual-lag choices), and `uncertainties` (ambiguous timestamps, borderline frames, unclear speech).
   - Output ONLY a single valid JSON object (no markdown fences, no commentary) matching:
     {
     "video_title": "string",
     "overall_summary": "string",
     "moments": [
     {
     "timestamp": "MM:SS or MM:SS–MM:SS range (seconds = primary/start timestamp)",
     "seconds": 0,
     "category": "Concept",
     "title": "string",
     "speech_summary": "string (1–2 sentences, or 2–3 sentence combined takeaway when merged)",
     "sub_points": ["optional short sub-beat bullet"],
     "transcript_excerpt": "string",
     "frame_file": "frame_0001_0010s.jpg or null",
     "selection_rationale": "string"
     }
     ],
     "trajectory": {
     "sources_used": ["string"],
     "sources_ignored": ["string"],
     "key_decisions": ["string"],
     "uncertainties": ["string"]
     }
     }

5. COMPLETENESS & CARD DETAIL (STRICT):
   - Do not collapse multiple distinct concepts, examples, or trade-offs into one broad card. Each distinct beat that adds a new idea, step, comparison, pitfall, or concrete outcome should get its own card or a clear sub-point.
   - Include `sub_points` on every card that contains two or more concrete supporting details: 2-4 short bullet strings, each a distinct point from the spoken content. Omit sub_points only when the beat truly has a single idea.
   - Do not omit concrete evidence, examples, numbers, or outcomes (for example: case-study results, pricing models, delivery formats, trade-offs). Skip only promo/intro/outro filler.
   - Before answering, check the full transcript: every substantive stretch should be represented by a card, and gaps between consecutive cards should be intentional filler only. Typical 10-minute explanatory videos naturally produce about 18-25 cards; never merge different topics just to reduce count.
