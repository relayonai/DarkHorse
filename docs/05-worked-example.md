# 05 · Worked Example: One Full Run

> ⚠️ **Illustrative sample data.** The game, players (Marcus Hale, Devin Okafor), stats, sources and Brox AI
> reply and results below are invented to show the pipeline end to end. They are not a real game or real research results.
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

## Stage 5: Judge, Phase A: consolidate and email → `examples/05_brox_request.json`

**Consolidation.** All 6 variants passed QC. One variation per copy angle, with the best-fitting visual for each, and both
concepts represented:

| Pre-score | A1 Hype | A2 Stat-shock | A3 POV |
|---|---|---|---|
| C1 Cold-Blooded | **8.0** | 7.4 | **8.3** |
| C2 The Receipt | 7.1 | **7.6** | 6.5 |

| Label | Variant | Approach | Objective |
|---|---|---|---|
| **Variation A** | V1-A1-C1 | Hype, for Knicks fans, cinematic silhouette | Shares and reposts from the winning fanbase |
| **Variation B** | V4-A2-C2 | Stat-shock, for stats/fantasy fans, receipt graphic | Saves and credibility |
| **Variation C** | V5-A3-C1 | Rival POV meme, pulls both fanbases into the comments, cinematic silhouette | Comments from the losing fanbase |

Preservation check: the copy and images are Agent 03/04's originals, and F1 and F2 are present in all three ✓.

**Email** (rendered from `templates/brox_request_email.md.j2`), one email for all three variations:

| Field | Value |
|---|---|
| To | efe@brox.ai |
| Subject | `[DH-BROX-20261211-NYKBOS-C0] DarkHorse evaluation request: Knicks @ Celtics (Dec 11), 3 Instagram variations` |
| Header | `X-DarkHorse-Workflow-ID: DH-BROX-20261211-NYKBOS-C0` |
| Body | Reference ID · context (game, storyline, key facts, audience) · 3 objectives · requested panel · Variation A/B/C (approach, objective, headline, visual, caption, hashtags, signed links to all formats) · 7 requested deliverables · reply instructions |
| Attachments | `…_Variation-A_4x5.jpg`, `…_Variation-B_4x5.jpg`, `…_Variation-C_4x5.jpg`, `…_scores_template.csv` |
| Sent | 03:49:02 UTC, attempt 1 → status **`AWAITING_BROX_RESPONSE`**, reply due by 03:49 UTC the next day, reminder at 09:49 |

## Stage 5: waiting (code only)
The run holds no worker. The inbox monitor watches the operations mailbox. Other games keep running.

## Stage 5: Judge, Phase B: report → `examples/05_brox_report.json`, `examples/05_judgment.json`

**Reply received** 09:12:40 UTC (5 h 24 min, before the reminder was due) from `efe@brox.ai`.
- Sender on the allowlist, SPF/DKIM/DMARC pass ✓ · matched by **email thread** (also has In-Reply-To + ID in the subject) ✓
- Attachments: `…_report.pdf` (842 KB) and the filled `…_scores.csv`. Both passed the type check, size limit and malware scan,
  were hashed and stored under `runs/run_20261211_nyk-bos/brox/DH-BROX-20261211-NYKBOS-C0/`.
- **Validation:** matched ✓ · all 3 variations ✓ · ranking + winner ✓ · findings for each ✓ · metric scores ✓ ·
  recommendations ✓ → `complete: true`, no follow-up needed.
- **Extraction:** scores from the CSV, findings and verbatims from the PDF, cross-checked → confidence 0.95.

**Brox AI's findings** (60 NBA-fan twins: knicks 15 · celtics 12 · casual 12 · stats/fantasy 9 · meme 12):

| Rank | Variation | Variant | Overall | 1st-choice | Knicks | Celtics | Casual | Stats | Meme |
|---|---|---|---|---|---|---|---|---|---|
| **1** | **C** | **V5-A3-C1** | **8.12** | **52%** | 8.9 | **7.9** | 8.0 | 6.9 | 8.4 |
| 2 | A | V1-A1-C1 | 7.36 | 33% | 8.8 | 5.8 | 7.6 | 6.8 | 7.3 |
| 3 | B | V4-A2-C2 | 6.16 | 15% | 6.6 | 5.0 | 5.7 | 7.9 | 5.9 |

**Conclusions (from the report):** Variation C is the clear winner because it's the only one that engages both fanbases · the
cinematic visual beat the typographic receipt · stat-led copy drives saves, not stop-scroll.
**Recommendations:** on rivalry games, keep one angle that invites the losing fanbase to comment · avoid stat-heavy copy on
stat-heavy visuals.

**Decision:** `winner` → **Variation C / V5-A3-C1** (8.12 ≥ 7.0, Brox AI's recommended winner, `score_source: brox_overall_score`).

**Sample verbatims:**
- *[celtics_fans]* "Hate this. Commenting anyway. That's the point, right?"
- *[meme_culture]* "The POV + the silhouette is perfect, I'd send this to my group chat"
- *[meme_culture on B]* "Too much reading, feels like a spreadsheet"

**Why the others lost (`diagnose_losers`):**
- A (V1): great with Knicks fans, but gave Celtics fans nothing to reply to (Brox AI weakness #1).
- B (V4): the stat copy repeated the stat-heavy receipt visual, so casual and meme fans found it too much to read.

**Learnings written to memory** (each cites the Brox AI report):

| Pattern | Dimension | Outcome | Confidence |
|---|---|---|---|
| On rivalry road wins, POV/rival-reaction framing beat pure hype | angle | won | 0.75 |
| Cinematic single-subject (C1) beat the typographic receipt (C2) | visual_concept | won | 0.70 |
| Stat-heavy copy on a stat-heavy visual is redundant | visual_concept | lost | 0.70 |
| Stat-shock copy drives saves, not stop-scroll | hook_formula | lost | 0.60 |

**Stored together:** the Brox AI report (`brox_reports`), the request with the 3 submitted variations (`brox_requests`),
the stage 03/04 outputs (`payloads`), and the email event log (`brox_email_events`), all linked by `run_id` and `workflow_ref_id`.

## Final output: content library record `lib_20261211_nyk-bos_V5`

| Field | Value |
|---|---|
| hook | POV: you're a Celtics fan at 0:04.1 in OT |
| caption | (A3 caption above) |
| hashtags | #Knicks #NewYorkForever #NBA #Celtics #MarcusHale #NBATwitter #Clutch |
| asset_1x1 / 4x5 / 9x16 | `runs/run_20261211_nyk-bos/variants/V5-A3-C1_{1x1,4x5,9x16}.png` |
| weighted_score | 8.12 (Brox AI report `brox_rpt_20261211_nyk-bos_c0`, 60 twins) |
| status | `ready` |

**Total time:** trigger 03:40 → email sent 03:49 (9 min automated) → Brox AI reply 09:12 → library 09:15 UTC.
End-to-end time is set by Brox AI's turnaround (here ~5.4 h).

---

## What a revision cycle would have looked like
If Brox AI's best score had been, say, 6.6 (below 7.0), the Judge would return `mode: "revise"` with notes built from Brox AI's
recommendations, such as:

```json
[
  {"target": "agent_03_voice", "note": "Brox AI: all hooks were celebration-only; add an angle that gives celtics_fans a reason to comment."},
  {"target": "agent_04_designer", "note": "Brox AI: the receipt visual duplicated the copy; replace it with a concept that shows the moment."}
]
```

The orchestrator re-runs only the named dimensions (Agent 02 with the notes → 03 → 04). Agent 05 then consolidates 3 new
variations and sends a **new email** with reference ID `DH-BROX-20261211-NYKBOS-C1`, which says which earlier request it follows.
After `MAX_REVISIONS` (2), the best variation across all cycles ships, marked below the threshold.

## What an incomplete report would have looked like
If the reply had ranked the variations but given no findings for Variation B, `validate_brox_report` would set
`complete: false, missing: ["findings for Variation B"]`. Agent 05 would send one follow-up in the same thread ("Thanks, Efe!
Could you add the findings for Variation B? Reference DH-BROX-20261211-NYKBOS-C0"), and the run would stay
`AWAITING_BROX_RESPONSE` until the completed reply was matched.
