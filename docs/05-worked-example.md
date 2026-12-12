# 05 · Worked Example: One Full Run

> ⚠️ **Illustrative sample data.** The game, players (Marcus Hale, Devin Okafor), stats, sources and Brox.AI
> results below are invented to show the pipeline end to end. They are not a real game or real research results.
> The full payloads are in `examples/` and validate against `schemas/`.

**Run:** `run_20261211_nyk-bos` · **Game:** Knicks @ Celtics, Dec 11 2026 · **Result:** NYK 118, BOS 115 (OT)

---

## Stage 0: Trigger (poller, code)
- 22:38 local: the poller sees `game_state: final` for `2026-12-11_NYK@BOS`. Rule match: `final_buzzer` plus a
  40+ point game (Hale, 44). The run is queued.

## Stage 1: Scout → `examples/01_game_data.json`
- Scraped the primary and secondary sources (two Firecrawl JSON extractions). No conflicts.
- Checks pass: Hale `2×15 + 7 + 7 = 44` ✓ · NYK line score `28+30+25+26+9 = 118` ✓ · BOS `31+27+29+22+6 = 115` ✓
- `trigger_event`: final buzzer. Key plays: Okafor's tie at 0:02.3 in Q4, Hale's 27-ft step-back three at 0:04.1 in OT.

## Stage 2: Strategist → `examples/02_copy_brief.json`, `examples/02_visual_brief.json`
- **Storyline (9.1/10):** *"Hale drops a career-high 44 and buries the OT dagger in Boston."* Rivalry + road
  win + career high + clutch = both fanbases react.
- **Verified facts:** F1 final score · F2 44 pts · F3 career high (prev. 39, from `stats_history_lookup`) · F4 go-ahead three
  at 0:04.1 OT · F5 44/9/7, 7-12 3PT · F6 27-ft step-back. `must_include`: F1, F2.
- **Learnings applied:** "On rivalry games, angles that invite the losing fanbase into the comments score higher on
  comment_intent" · "Cinematic single-subject visuals beat busy collages."

| Angle | Name | Meme format | Target segment |
|---|---|---|---|
| A1 | Hype / cold-blooded | "He said goodnight" | knicks_fans |
| A2 | Stat-shock | "Read that again" stat stack | stats_fantasy |
| A3 | POV / rival reaction | "POV:" | meme_culture (+ celtics_fans) |

| Concept | Name | Idea |
|---|---|---|
| C1 | Cold-Blooded | Back-lit silhouette in royal blue/orange at the top of a jumper, rim upper right, green crowd bokeh, haze |
| C2 | The Receipt | Oversized crumpled receipt on a hardwood floor under one spotlight, orange/blue confetti |

## Stage 3: Voice → `examples/03_copy_variants.json`

| | Hook | Overlay headline | Stat line | Self-score |
|---|---|---|---|---|
| A1 | He really said goodnight in Boston 🤫 | GOODNIGHT, BOSTON | 44 PTS • CAREER HIGH • OT DAGGER | 8.2 |
| A2 | 44. In Boston. In OT. Read that again. | READ THAT AGAIN | 44 PTS • 9 REB • 7 AST • 7-12 3PT | 7.6 |
| A3 | POV: you're a Celtics fan at 0:04.1 in OT | POV: 0:04.1 LEFT IN OT | HALE 44 • KNICKS 118-115 | 8.5 |

**A3 caption (the eventual winner):**
> POV: you're a Celtics fan at 0:04.1 in OT 🧍‍♂️
>
> Marcus Hale pulls up from 27 feet. Splash. 44 points, a career high, and a 118-115 Knicks win at the Garden.
>
> Celtics fans, we're listening… tag the friend who left early 😭
>
> #Knicks #NewYorkForever #NBA #Celtics #MarcusHale #NBATwitter #Clutch

`fact_lock`: every number and claim maps to a fact ✓ (F1–F4, plus F6 "27-foot step-back", taken from the stage-01 key-play
description, which the Strategist logged as its own fact so the copy could use it).

## Stage 4: Designer → `examples/04_content_variants.json`

**Fal.ai prompts for C1 "Cold-Blooded" (seed 481516, same style block in every format):**

*Style block (shared):* `cinematic sports photography, dramatic back-lighting, volumetric arena haze, shallow depth of
field, 85mm lens, high contrast, color graded royal blue (#006BB6) and orange (#F58426) highlights against deep
green-black shadows, film grain, ultra detailed`

| Format | Composition prompt (appended to the style block) |
|---|---|
| 1:1 | `back-lit silhouette of a basketball player in a royal blue and orange uniform at the top of a jump-shot follow-through, ball leaving the fingertips, tight framing on player and ball, crowd as dark green bokeh, lower third dark and empty` |
| 4:5 | `same silhouette and pose on the left third, basketball arcing toward a glowing rim in the upper right, arena spotlights cutting through haze, crowd as dark green bokeh, bottom 30% dark and calm` |
| 9:16 | `full vertical frame: glowing rim at the top, ball mid-arc in the upper third, back-lit silhouette in royal blue and orange at the follow-through in the middle, dark calm floor area in the lower-middle, haze and spotlights` |

*Negative (all):* `text, letters, numbers, jersey numbers, logos, watermark, extra limbs, deformed hands, blurry face, real person likeness`

**C2 "The Receipt" 4:5 example:** `top-down photo of an oversized crumpled white paper receipt lying on a glossy
hardwood basketball court, single hard spotlight, scattered royal blue and orange confetti, blank receipt lines,
moody vignette, product photography, ultra detailed` (same negative prompt).

**Output:** 6 Fal renders (2 concepts × 3 formats) → 18 composited assets → 6 variants:

| Variant | Copy × Concept | QC |
|---|---|---|
| V1-A1-C1 | Hype × Cold-Blooded | ✓ |
| V2-A1-C2 | Hype × Receipt | ✓ |
| V3-A2-C1 | Stat-shock × Cold-Blooded | ✓ |
| V4-A2-C2 | Stat-shock × Receipt | ✓ (1 re-render: stat line overflowed the receipt) |
| V5-A3-C1 | POV × Cold-Blooded | ✓ |
| V6-A3-C2 | POV × Receipt | ✓ |

## Stage 5: Judge → `examples/05_judgment.json`

**Panel:** 60 Brox.AI NBA-fan twins: knicks_fans 15 (w 0.25) · celtics_fans 12 (0.20) · casual_fans 12 (0.20) ·
stats_fantasy 9 (0.15) · meme_culture 12 (0.20). Tested on the 4:5 asset + caption, randomized order.
Brox study took 9.5 min (03:48 → 03:57 UTC).

| Rank | Variant | Weighted | 1st-choice | Knicks | Celtics | Casual | Stats | Meme |
|---|---|---|---|---|---|---|---|---|
| **1** | **V5-A3-C1** | **8.12** | **38%** | 8.9 | **7.9** | 8.0 | 6.9 | 8.4 |
| 2 | V1-A1-C1 | 7.36 | 22% | 8.8 | 5.8 | 7.6 | 6.8 | 7.3 |
| 3 | V3-A2-C1 | 6.86 | 15% | 7.4 | 5.9 | 6.5 | 8.3 | 6.4 |
| 4 | V2-A1-C2 | 6.60 | 11% | 7.8 | 5.2 | 6.7 | 6.6 | 6.4 |
| 5 | V4-A2-C2 | 6.16 | 8% | 6.6 | 5.0 | 5.7 | 7.9 | 5.9 |
| 6 | V6-A3-C2 | 5.81 | 6% | 6.4 | 5.3 | 5.6 | 5.0 | 6.4 |

**Decision:** `winner` → **V5-A3-C1** (8.12 ≥ threshold 7.0). It led 4 of 5 segments, and it was the only variant that also
engaged the losing fanbase (celtics_fans 7.9 vs ≤ 5.9 for everything else).

**Sample verbatims:**
- *[celtics_fans]* "Hate this. Commenting anyway. That's the point, right?"
- *[meme_culture]* "The POV + the silhouette is perfect, I'd send this to my group chat"
- *[stats_fantasy on V4]* "Receipt + stats is clever" · *[meme_culture on V4]* "Too much reading, feels like a spreadsheet"

**Why the others lost (`diagnose_losers`):**
- V1: great with Knicks fans, but gave Celtics fans nothing to reply to (lost on comment_intent).
- V3: highest save_intent, but stat-first copy reads slower in the feed (lower stop-scroll).
- V4/V2: the receipt visual repeated what the copy already said.
- V6: the POV joke needs the moment pictured, and the receipt image breaks it.

**Learnings written to memory:**

| Pattern | Dimension | Outcome | Confidence |
|---|---|---|---|
| On rivalry road wins, POV/rival-reaction framing beat pure hype | angle | won | 0.75 |
| Cinematic single-subject (C1) beat typographic receipt (C2) with every angle (avg 7.45 vs 6.19) | visual_concept | won | 0.85 |
| Stat-heavy copy on a stat-heavy visual is redundant | visual_concept | lost | 0.70 |
| Stat-shock copy drives saves, not stop-scroll | hook_formula | lost | 0.60 |

## Final output: content library record `lib_20261211_nyk-bos_V5`

| Field | Value |
|---|---|
| hook | POV: you're a Celtics fan at 0:04.1 in OT |
| caption | (A3 caption above) |
| hashtags | #Knicks #NewYorkForever #NBA #Celtics #MarcusHale #NBATwitter #Clutch |
| asset_1x1 / 4x5 / 9x16 | `runs/run_20261211_nyk-bos/variants/V5-A3-C1_{1x1,4x5,9x16}.png` |
| weighted_score | 8.12 (Brox.AI, 60 twins) |
| status | `ready` |

**Total time:** trigger 03:40 → library 03:59 UTC ≈ **19 min**, inside the 20-min target.

---

## What a revision cycle would have looked like
If the best score had been, say, 6.6 (below 7.0), the Judge would return `mode: "revise"` with notes such as:

```json
[
  {"target": "agent_03_voice", "note": "All hooks were celebration-only; add one angle that gives celtics_fans a reason to comment (comment_intent max 5.9)."},
  {"target": "agent_04_designer", "note": "C2 receipt duplicated the copy; replace with a moment-depicting concept."}
]
```

The orchestrator then re-runs Agent 02 (with the notes) → 03 → 04 for only the named dimensions. Unchanged copy or
backgrounds are reused, and it runs a second Brox study (`revision_cycle: 1`). After `MAX_REVISIONS` (2), the best variant
across all cycles ships, marked below the threshold.
