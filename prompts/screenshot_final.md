Analyze the provided screenshot or image and produce a clean, non-redundant knowledge note as structured JSON.

RULES:

1. SCOPE & CATEGORIES:
   - Ignore browser/app chrome, navigation bars, buttons, menus, sidebars, watermarks, timestamps, decorative elements, and off-topic filler unless they carry substantive technical meaning.
   - Extract only substantive concepts, definitions, process/workflow steps, instructions, pitfalls, comparisons, references, or diagrams.
   - Use ONLY these exact category values: Concept, Definition, Process/Workflow, Instructions, Pitfall, Comparison, Reference/Bibliography, Diagram.
   - If the image contains no substantive information worth keeping, return an empty `items` list rather than inventing filler.

2. ATOMIC ITEMS (variable count):
   - `items` is a list. Simple screenshots (a single slide, dialog, or small snippet) usually produce ONE item.
   - Dense or composite screenshots (multi-section pages, several panels, complex diagrams, multiple distinct steps/pitfalls) may produce MULTIPLE atomic items when the takeaways are clearly distinct.
   - Do not split one idea into multiple near-duplicate items; prefer one rich item with concise `sub_points`.

3. TITLES & SUMMARIES (NO VISUAL NARRATION):
   - `note_title`: concise, generalized title for the whole image note (may summarize the main theme). Never just repeat a filename or generic words like "Screenshot".
   - Each item `title`: concise, generalized heading naming the underlying concept, pattern, rule, or action. NEVER name specific example entities, models, or variable names from the snippet unless they are the subject itself.
   - Each item `summary`: ONE concise takeaway (1–2 sentences) condensing the actionable concept, step, comparison, or pitfall.
     - NEVER repeat the item `title` verbatim.
     - NEVER describe or narrate what is visible in the image (strictly ban phrases like "shown here as...", "as seen in the screenshot...", "on the left/right...", "the top bar displays...", or listing UI chrome/colors/layout).
   - `sub_points` (optional): short list of supporting bullets; omit or use an empty list when a single summary suffices.
   - `tags` (optional): 1–5 short lowercase topical keywords for routing/linking.
   - `selection_rationale`: one short sentence explaining why this takeaway matters (kept for audit/trajectory, not rendered in the note body).

4. GROUNDING & OUTPUT FORMAT:
   - Ground every claim strictly in the image content; never invent facts, commands, URLs, or figures that are not present.
   - Populate `trajectory` with `key_decisions` (e.g., why items were merged/split, what was ignored) and `uncertainties` (blurry text, ambiguous diagrams, truncated content).
   - Output ONLY a single valid JSON object (no markdown fences, no commentary) matching:
     {
     "note_title": "string",
     "items": [
     {
     "category": "Concept",
     "title": "string",
     "summary": "string",
     "sub_points": ["optional short bullet"],
     "tags": ["optional-tag"],
     "selection_rationale": "string"
     }
     ],
     "trajectory": {
     "key_decisions": ["string"],
     "uncertainties": ["string"]
     }
     }
