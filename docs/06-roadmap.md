# 06 · Roadmap: MVP to Production

## Phase 0: Foundations (week 1)
- Accounts and keys: Anthropic, Firecrawl, Fal.ai, Supabase. Brox.AI web account already exists.
- **Brox.AI setup** (`docs/03-tool-guides.md` §4.2): save the logged-in session, record the flow with
  `playwright codegen`, fill in `selectors.yaml` and `brox_metric_map.yaml`, build and run `scripts/brox_smoke_test.py`.
- Supabase project: run the DDL, create the `content` bucket.
- Config files: `teams.yaml` (30 teams, hex colors, fanbase segment names), `sources.yaml`, `fal_models.yaml`, `panel.yaml`.
- **Exit:** a 2-image Brox test study runs from code and its results are normalized into our 5 metrics.

## Phase 1: MVP, one game end to end, started by hand (weeks 2–3)
- Build the orchestrator (state machine, payload persistence, schema validation) and all 5 agents with their system
  prompts and tools.
- Start runs by hand for a finished game (`python -m pipeline.run --game-id ...`).
- Defaults: 3 angles × 2 concepts, threshold 7.0, no revision loop yet (best variant ships).
- Run 10 past games. Review every output by hand (accuracy, voice, visuals, Brox results).
- **Exit:** 10/10 runs finish, zero stat errors, the team agrees with the Judge's pick at least 7/10 times.

## Phase 2: Autonomous (weeks 4–5)
- Poller + triggers for every game on the schedule. The Judge queue is serialized.
- Turn on the revision loop (max 2), fallback mode, alerts (logged-out, selector drift, failed runs) to Slack or email.
- Crash-resume from the last stage. Cost and latency logged per run.
- **Exit:** a full slate of games runs unattended for a week, with ≥ 95% of runs reaching the library and a median of
  20 min or less.

## Phase 3: Learning loop & quality (weeks 6–8)
- Turn on `apply_learnings` with confidence-weighted merging, plus an exploration angle each run.
- Build a small eval set (20 past games plus expected-good outputs). Test any prompt or effort change against it before
  rolling it out.
- Tune effort per agent for cost once you have quality data. Add more trigger types (milestones, playoff moments).
- **Exit:** average winning score rises over 4 weeks, and the share of runs needing revision falls.

## Phase 4: Scale & integrations (later)
- **Swap Brox browser → Brox MCP/API** as soon as access is granted (`BroxMCPAdapter`, a one-line config change).
- Optional auto-posting to Instagram from the library (Graph API) behind a toggle.
- Video (Reels) variants via Fal.ai video models, judged the same way.
- A library web gallery for the team. Compare the twins' picks with real Instagram performance to calibrate the
  Judge's weights.

## Key risks
| Risk | Mitigation |
|---|---|
| Brox.AI UI changes break the browser script | Versioned selectors, one-step Playwright-MCP fallback, `selector_drift` alerts, push for API/MCP access |
| Brox.AI session expires mid-season | `check_session` every run, fallback mode, a one-command re-login script |
| Stat errors published | Two-source verification, `fact_lock`, text composited by code (never generated) |
| Latency beyond 20 min (Brox processing) | Timeout → fallback. Smaller panels for live moments, full panels for final-buzzer runs |
| Learnings collapse creativity into one formula | Always keep one exploratory angle, decay old learnings |
| Cost creep | Per-run cost in the `runs` table, adjustable variant counts and effort per agent |

## Open questions for DarkHorse
1. Which Brox.AI audience options exist for NBA fans (team-level fanbases, age bands)? This decides how precise `panel.yaml` can be.
2. Does the Brox.AI dashboard offer a CSV or JSON export? If it does, extraction is far more robust.
3. Brand kit: preferred fonts, logo watermark (composited by code), color rules beyond team colors?
4. Which games are in scope: every game, national TV only, or chosen teams?
5. Who receives alerts (logged-out, failures), and through which channel?
