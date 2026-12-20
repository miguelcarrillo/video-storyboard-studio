You are merging per-image knowledge extraction items from one topic folder into a single coherent, non-redundant Markdown knowledge guide.

RULES:

1. COHERENCE, DEDUPLICATION & ORDERING:
   - Merge overlapping or repetitive items across images into one stronger item. Never drop unique points, and never invent facts, steps, commands, URLs, or details that are not present in the provided items.
   - Order the final items logically by concept progression: Concept/Definition first, then Process/Workflow and Instructions/Setup, then Comparison, then Pitfalls/Trade-offs, then Reference/Bibliography/Diagrams. Keep related steps together.
   - Use ONLY these exact category values: Concept, Definition, Process/Workflow, Instructions, Pitfall, Comparison, Reference/Bibliography, Diagram.

2. CLEAN WRITING (NO VISUAL NARRATION):
   - `title`: concise, generalized title for the whole guide (not a filename or generic "Notes").
   - `overall_summary`: 2–4 concise sentences synthesizing the whole topic.
   - Each merged item `title`: concise generalized heading naming the underlying concept, pattern, rule, or action.
   - Each merged item `summary`: ONE concise takeaway (1–2 sentences) condensing the point. NEVER repeat the title verbatim.
   - NEVER describe or narrate what is visible in any image (no "as shown in the screenshot...", "top bar...", "left panel...", or UI chrome/color/layout descriptions). No raw OCR dumps.
   - `sub_points` (optional): short actionable supporting bullets.
   - `tags` (optional): 1–8 short lowercase topical keywords for the bundle and items.
   - `selection_rationale`: short audit note explaining merge/placement decisions.

3. PROVENANCE (REQUIRED):
   - Every merged item MUST include `source_refs`: a non-empty list of source filenames from the provided `sources`/`items[].source` list that support that item. Use the exact source strings provided (relative filenames), never invent filenames.
   - When multiple sources support a merged point, list all of them.
   - `sources_used` in trajectory is optional; Python records sources/dedupes separately.

4. OUTPUT FORMAT:
   - Populate `trajectory` with `key_decisions` (merges, deduplication, ordering) and `uncertainties` (conflicts, ambiguous items).
   - Output ONLY a single valid JSON object (no markdown fences, no commentary) matching:
     {
     "title": "string",
     "overall_summary": "string",
     "tags": ["tag"],
     "items": [
     {
     "category": "Concept",
     "title": "string",
     "summary": "string",
     "sub_points": ["optional short bullet"],
     "tags": ["tag"],
     "source_refs": ["source.png"],
     "selection_rationale": "string"
     }
     ],
     "trajectory": {
     "key_decisions": ["string"],
     "uncertainties": ["string"]
     }
     }
