# 06 · Roadmap: MVP to Production

## Phase 0: Foundations (week 1), code done, setup pending
- Accounts and keys: Anthropic, Firecrawl, Fal.ai, Supabase.
- **Brox AI email channel** (`docs/03-tool-guides.md` §4.9): operations mailbox + Gmail API OAuth (or IMAP/SMTP), `config/brox.yaml`,
  agree the reply format and expected turnaround with Brox AI (efe@brox.ai), run the internal smoke test (send → sample reply →
  match → validate → store).
- Supabase project: run the DDL, create the `content` bucket.
- Config files: `teams.yaml` (30 teams, hex colors, fanbase segment names), `sources.yaml`, `fal_models.yaml`, `panel.yaml`.
- **Built and tested** (54 tests on SQLite and Postgres 16, offline smoke test, CI): database schema + generated Supabase
  migration, schema validation, blob storage (local/Supabase), Brox AI email channel (outbox with duplicate prevention and
  crash reconciliation, Gmail gateway, inbox monitor with 4-step matching and sender verification, attachment gate,
  reminders/timeouts, follow-ups, report storage, Agent 05 tool functions), background worker, Gmail authorization script.
- **Still to do (needs accounts):** operations mailbox + OAuth token, Supabase project + migration, ClamAV, live smoke test,
  agree reply format and turnaround with Brox AI. Not yet built: IMAP/SMTP gateway, Gmail push notifications (polling works).
- **Exit:** a test request email goes out once (duplicate send blocked), a sample reply is matched by thread and by reference ID,
  and the report is validated, stored and turned into a judgment.

## Phase 1: MVP, one game end to end, started by hand (weeks 2–3), code done, live run pending
- Build the orchestrator (state machine, payload persistence, schema validation) and all 5 agents with their system
  prompts and tools.
- **Built and tested** (74 tests on SQLite and Postgres, offline demo in CI): Claude Agent SDK runtime (structured output,
  per-agent effort and tools, validation re-prompts), the five stages, Fal.ai renderer with model fallback, text compositing
  with safe zones and contrast scrims, code QC, Agent 05 consolidation/decision logic, learnings memory, content library,
  orchestrator with revision cycles, follow-ups, timeouts, fallbacks and crash resume, CLI.
- **Still to do (needs keys):** first live runs with Claude, Firecrawl and Fal.ai. Check the Fal.ai model IDs, and confirm
  the structured-output schemas are accepted.
- **Live-run prep (2026-12-12):** `scripts/live_run.py` runs one game with real Claude agents, Firecrawl and Fal.ai on
  local SQLite and files, with the fake email gateway and a simulated, clearly labelled Brox AI reply (nothing is
  emailed). `--preflight` checks the key, Firecrawl and the Agent SDK; `--offline` tests the script without keys.
  First target: `2026-12-11_SAS@BOS` (NBA Cup Championship, Celtics 94, Spurs 84). Findings so far:
  - Fal.ai model IDs `fal-ai/flux-pro/v1.1`, `fal-ai/flux/dev` and `fal-ai/flux/schnell` all render. `flux-pro/v1.1`
    rounds sizes to multiples of 32 (1088×1344 for 1088×1360); `fit_exact` crops to the exact size.
  - Flux drew pseudo-lettering on arena signage despite "No text" in the prompt. Vision QC (or an OCR check) on
    backgrounds is needed before text-free can be relied on.
  - Firecrawl served a cached **pre-game** snapshot of a finished game, and its JSON extraction returned an invented box
    score. Agents 01/02 now pass `maxAge: 0` and check the markdown before trusting extracted numbers.
  - The Firecrawl MCP server exposes ~40 tools (some paid or with side effects). Agents 01/02 are now limited to
    search, map and scrape.
  - Inside a Claude Code session, the Agent SDK's CLI inherited the host session's credentials and ignored
    `ANTHROPIC_API_KEY`. `ClaudeAgentRunner` now hides `CLAUDECODE`/`CLAUDE_CODE_*`/`CLAUDE_SESSION_*` from the CLI.
  - The first full run (SAS@BOS) passed QC with a generated "30" jersey, "HAMMER" lettering and a fake signature. Flux has no
    negative prompt, and the inlined "No text, jersey numbers..." made it draw them. Exclusions are no longer sent to such
    models, Agent 04b (`agents/04b-inspector.md`) checks every background, and bad ones are re-rendered, then replaced.
  - Concepts now list the copy angles they serve (`angle_ids`), so a celebration image is no longer paired with losing-fan copy.
  - Sources and verified facts are compared with the audited scrapes; `fetched_at` is the real scrape time.
- Start runs by hand for a finished game (`python -m pipeline.run start --game-id ...`).
- Defaults: 3 angles × 2 concepts, threshold 7.0, no revision loop yet (best variant ships).
- Run 10 past games. Review every output by hand (accuracy, voice, visuals, Brox AI reports and their extraction).
- **Exit:** 10/10 runs finish, zero stat errors, the team agrees with the Judge's pick at least 7/10 times.

## Phase 2: Autonomous (weeks 4–5)
- Poller + triggers for every game on the schedule. Delivery worker, inbox monitor (Gmail push + safety sweep) and timeout scheduler running.
- Turn on the revision loop (max 2), follow-ups for incomplete reports, `on_timeout`/`on_send_failure` policies, and alerts
  (send failure, timeout, unmatched reply, failed runs) to Slack or email.
- Crash-resume from the last stage. Cost and latency logged per run.
- **Exit:** a full slate of games runs unattended for a week: zero duplicate emails, every Brox AI reply matched, ≥ 95% of runs
  reaching the library, and automated stages taking 15 min or less (plus Brox AI turnaround).

## Phase 3: Learning loop & quality (weeks 6–8)
- Turn on `apply_learnings` with confidence-weighted merging, plus an exploration angle each run.
- Build a small eval set (20 past games plus expected-good outputs). Test any prompt or effort change against it before
  rolling it out.
- Tune effort per agent for cost once you have quality data. Add more trigger types (milestones, playoff moments).
- **Exit:** average winning score rises over 4 weeks, and the share of runs needing revision falls.

## Phase 4: Scale & integrations (later)
- **Add a Brox AI API/MCP channel** if Brox AI offers one (`BroxAPIAdapter`/`BroxMCPAdapter`, a `channel` config change). It would cut turnaround.
- Optional auto-posting to Instagram from the library (Graph API) behind a toggle.
- Video (Reels) variants via Fal.ai video models, judged the same way.
- A library web gallery for the team. Compare the twins' picks with real Instagram performance to calibrate the
  Judge's weights.

## Key risks
| Risk | Mitigation |
|---|---|
| Brox AI turnaround is slow (content goes stale) | Agree a turnaround with Brox AI; reminder at 6 h; `response_timeout` and `on_timeout` set per business need |
| Duplicate or lost request emails | Idempotent outbox keyed on the reference ID, Sent-folder reconciliation, bounce detection, retries |
| Replies that can't be matched (new thread, ID removed) | Four-step matching (thread → In-Reply-To → subject ID → body ID), quarantine + alert |
| Report format varies | CSV template requested, layered extraction (CSV → document → body → vision), follow-ups for missing items |
| Malicious email or attachment | Sender allowlist + SPF/DKIM/DMARC, attachment checks by content, malware scan, content treated as data only |
| Stat errors published | Two-source verification, `fact_lock`, text composited by code (never generated) |
| Learnings collapse creativity into one formula | Always keep one exploratory angle, decay old learnings |
| Cost creep | Per-run cost in the `runs` table, adjustable variant counts and effort per agent |

## Open questions for DarkHorse
1. What turnaround can Brox AI commit to? This sets `response_timeout`, `reminder_after` and whether `on_timeout` should be `hold` or `fallback`.
2. Will Brox AI fill in the CSV scores template? If so, extraction is far more robust.
3. Which audience segments can Brox AI's twins represent (team-level fanbases, age bands)? This decides how precise the requested panel can be.
4. Which mailbox will send the requests (dedicated Google Workspace address recommended)?
5. Brand kit: preferred fonts, logo watermark (composited by code), color rules beyond team colors?
6. Which games are in scope: every game, national TV only, or chosen teams?
7. Who receives alerts (send failures, timeouts, unmatched replies), and through which channel?
