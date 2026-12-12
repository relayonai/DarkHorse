# 02 · Custom Skill Specifications

Each skill is one of two types:
- **LLM skill**: instructions and know-how packaged as `runtime/<agent>/.claude/skills/<skill>/SKILL.md`.
  The agent loads it when relevant. Use these for judgment and creativity.
- **Tool skill**: a deterministic Python function exposed as a custom tool. Use these for anything that must be
  exact, repeatable or touch an external service.

Most skills pair the two: the SKILL.md teaches the agent *when and how* to use the tool.

---

## Agent 01

### `discover_game_pages` · tool + LLM
- **Purpose:** find today's game URLs on the primary and secondary sources.
- **Input:** `date`, `team_abbrs?`. **Output:** `[{game_id, primary_url, secondary_url}]`
- **Logic:** Firecrawl *map* on each source's scoreboard section, filtered by date pattern. Match games across
  sources by team pair + date. Cache for the day in `config/sources.yaml` runtime cache.

### `scrape_live_game` · tool
- **Purpose:** structured extraction of one game from one source.
- **Input:** `url`, `extraction_schema` (game + box score subset). **Output:** partial `01_game_data` fields + `source_ref`
- **Logic:** Firecrawl scrape with JSON format + schema, a wait for JavaScript render, retries with backoff.
  Runs the points identity per row and the line-score sum. A failing row triggers one re-scrape.

### `detect_moment` · tool (rules) + LLM (edge cases)
- **Purpose:** decide whether the data crosses a trigger in `config/triggers.yaml`.
- **Input:** normalized game data. **Output:** `trigger_event` or `null`
- **Logic:** code rules first (final, ≥40 pts, triple-double, last-2-min lead change, upset). The LLM only
  judges "record" claims, and must confirm them with a source.

### `normalize_and_dedupe` · tool
- **Purpose:** merge the sources into one payload.
- **Logic:** map each source's field names to the schema. Match players by normalized name + team. Where
  values differ, use the primary source and append to `conflicts[]`.

---

## Agent 02

### `validate_stats` · tool
- **Purpose:** decide which facts are `verified`.
- **Logic:** a fact is verified if both sources agree, or the value comes from `stats_history_lookup` with a source
  URL. Otherwise `verified: false`.

### `rank_storylines` · LLM
- **Purpose:** choose the story.
- **Input:** game data + enriched context. **Output:** ranked candidates with scores
- **Rubric (0–10 each, weighted):** rarity 0.30 (how often does this happen?) · star power 0.20 · drama 0.25
  (clutch, OT, rivalry) · fan emotion 0.25 (will both fanbases react?). Adjusted by learnings: +0.5 for a
  storyline type that won ≥2 times in the last 30 days.

### `context_enricher` · tool + LLM
- **Purpose:** add "first since…", career-high and streak context.
- **Logic:** query `stats_history_lookup`. The LLM chooses which context makes the story bigger. Every item becomes
  a `verified_facts` entry with a source.

### `apply_learnings` · tool + LLM
- **Purpose:** bias briefs toward what has won before.
- **Logic:** `learnings_query(storyline_type, limit=20)`. Use patterns with confidence ≥ 0.6. Always keep one
  exploratory angle (explore/exploit so the system doesn't collapse onto one formula).

### `write_copy_brief` / `write_visual_brief` · LLM + `validate_payload`
- **Purpose:** produce the two briefs.
- **Checklist:** `N_ANGLES` distinct emotional registers, each with a `target_segment`, the losing fanbase
  covered · `N_CONCEPTS` visually distant concepts · overlay zones reserved · no text/logos/likeness requested.

---

## Agent 03

### `hook_generator` · LLM
- **Purpose:** at least 5 hooks per angle, across formulas (stat shock, POV, curiosity gap, direct address,
  understatement, "read that again"). Keep the best plus 2 alternates.
- **Rule:** under 10 words, first 3 words carry the punch, must work without the image.

### `caption_writer` · LLM
- **Template:** `hook` → blank line → payoff (2–3 short lines with the must-include facts) → blank line →
  call to action aimed at the angle's target segment. Under `caption_max_words`.

### `overlay_text` · LLM
- **Output:** `headline` (≤ 6 words, thumbnail-readable) + `stat_line` (e.g. `44 PTS • CAREER HIGH • OT DAGGER`).

### `hashtag_selector` · LLM + list
- **Logic:** 5–10 tags: 2 team, 1–2 player, 1–2 league, 1 culture/trend, optional 1 niche (fantasy, stats).
  Checked against a banned-tag list in `config/hashtags_blocklist.txt`.

### `fact_lock` · tool
- **Purpose:** catch invented facts.
- **Logic:** pull every number and named claim out of the hook, caption and overlay (regex + LLM
  claim extraction). Each must map to a `fact_id` in the brief. Any unmapped claim is an error that forces a rewrite.

### `self_critique` · LLM
- **Rubric (0–10):** hook strength 0.35 · voice fit (meme/culture) 0.25 · clarity 0.20 · accuracy 0.20 (from
  `fact_lock`). Rewrite anything under 7.5. Max 2 rewrite rounds.

---

## Agent 04

### `visual_prompt_builder` · LLM
- **Output structure:** `subject · action · setting · lighting · lens/camera · composition (with overlay zone) ·
  palette (hex → color words) · style references · negative prompt`.
- **Negative prompt always includes:** text, letters, numbers, jersey numbers, logos, watermark, extra limbs,
  deformed hands, blurry face.

### `model_router` · tool
- **Logic:** `concept type → model id` from `config/fal_models.yaml` (e.g. `cinematic_scene`,
  `illustration`, `graphic_texture`), with a fallback model ID for each.

### `multi_format_render` · tool (`fal_render`)
- **Logic:** for each concept, submit 3 Fal jobs (1:1, 4:5, 9:16) with the **same seed and style prompt**, only
  the composition notes changed. Request the model's closest supported size at the same aspect ratio (≥1080 on the
  short side), then center-crop and resize to the exact target. All jobs run in parallel.

### `text_overlay_compositor` · tool (`compose_overlay`)
- **Logic:** Pillow text rendering into the format's safe zone, using the concept's typography spec. Auto-fits
  font size, adds a gradient or shadow scrim when contrast is under 4.5:1. Returns the contrast ratio and text box.

### `visual_qc` · tool + LLM vision
- **Code checks:** exact dimensions · text box inside the safe zone · contrast ≥ 4.5:1 · overlay string equals the copy variant.
- **Vision check (LLM via `image_inspect`):** artifacts, cropped subject, readability at thumbnail size.
- **On fail:** re-render the background with a new seed (≤ 2), then mark failed.

---

## Agent 05

### `build_twin_panel` · tool
- **Logic:** read `config/panel.yaml`. Map the two teams to their fanbase segments, giving the winning side 0.25 and
  the losing side 0.20, plus `casual_fans` 0.20, `stats_fantasy` 0.15, `meme_culture` 0.20. Default panel size is
  60 twins (counts proportional to weights). Output the `panel` object.

### `run_preference_session` · tool (`brox_*`)
- **Logic:** check session → create study (name `DH {run_id} c{cycle}`) → upload each variant's 4:5 image +
  caption in randomized order → set audience from the panel → attach the standard question set → start →
  poll every 30 s until completed or `BROX_TIMEOUT`.

### `extract_results` · tool
- **Order of preference:** (1) the dashboard's export file (CSV/JSON) → (2) DOM table scrape → (3) screenshots read
  by the agent with vision, marked `extraction: "vision"` and lower confidence.
- **Normalization:** `config/brox_metric_map.yaml` maps Brox's field names and scales to our 5 metrics (0–10).
  Ranking-only results are converted with Borda points.

### `score_and_decide` · tool
- **Logic:** compute segment scores → weighted score → rank → apply the threshold, QC and tie-break rules (see the
  Judge prompt §7) → `decision`.

### `diagnose_losers` · LLM
- **Output:** for each non-winner, one or two sentences naming the dimension that lost (angle / hook / concept /
  pairing) with a segment or verbatim as evidence.

### `write_learnings` · LLM + tool (`learnings_write`)
- **Logic:** compare variants that share a copy or a concept to isolate effects (e.g. same concept, different
  angle → the angle effect). Write patterns that carry to other games, with `dimension`, `outcome`, `evidence` and
  `confidence` (effect size × cross-segment consistency). Merge with existing patterns: repeated
  confirmations raise confidence, contradictions lower it.
