# DarkHorse
Building the future in Investor Exchange tap by tap!

## NBA Fan Content Engine: design package

An autonomous five-agent pipeline that turns live NBA games into Instagram content. Agent 05 sends three variations
by email to **Brox AI**, an external evaluation layer using digital twins of NBA fans, and only the winner from Brox AI's report is
saved to the content library.

```
01 Scout ──► 02 Strategist ──► 03 Voice ──► 04 Designer ──► 05 Judge ──► Content library
Firecrawl    storyline +       3 copy       Fal.ai +        3 variations    (Supabase)
             briefs            variants     composited      emailed to
                ▲              (meme voice)  text, 6 vars   Brox AI ⇄ report
                └──────── revision notes + learnings ◄───────┘
```

**Decisions:** Python + Claude Agent SDK · all agents on `claude-opus-5-5` (effort tuned per agent) · winner goes to
a content library (no auto-posting) · Brox AI reached by email (efe@brox.ai) with an idempotent outbox and an inbox monitor ·
meme/culture-heavy brand voice.

| # | Deliverable | File |
|---|---|---|
| 0 | Master prompt (v4) | [`docs/00-master-prompt.md`](docs/00-master-prompt.md) |
| 1 | Architecture diagram & tech stack | [`docs/01-architecture.md`](docs/01-architecture.md) |
| 2 | System prompts for all 5 agents | [`agents/`](agents/) |
| 3 | Custom skill specs | [`docs/02-skills.md`](docs/02-skills.md) |
| 4 | Tool integration guides (Firecrawl, Fal.ai, Brox AI email, Supabase, Agent SDK) | [`docs/03-tool-guides.md`](docs/03-tool-guides.md) |
| 5 | JSON schemas for every handoff | [`docs/04-data-contracts.md`](docs/04-data-contracts.md) · [`schemas/`](schemas/) |
| 6 | Worked example (raw data → 6 variants → 3 variations emailed → Brox AI report → library) | [`docs/05-worked-example.md`](docs/05-worked-example.md) · [`examples/`](examples/) |
| 7 | Roadmap, risks, open questions | [`docs/06-roadmap.md`](docs/06-roadmap.md) |
| 8 | Run the agents on open-source models (Modal) instead of Claude | [`docs/07-open-models.md`](docs/07-open-models.md) |
| 9 | Interactive pipeline UI: the five agents, the run states and every skill (open in a browser) | [`docs/pipeline-ui.html`](docs/pipeline-ui.html) |

## Code (Phase 0: Brox AI email channel · Phase 1: orchestrator and agents)

```
pipeline/
├── db.py, state.py, contracts.py, config.py, storage.py   # schema, run states + event log, validation, config, blobs
├── orchestrator.py     # run state machine: stages, waiting on Brox AI, revisions, fallbacks, resume, library
├── run.py              # CLI: demo, start, status, advance, retry, worker, library
├── agents/runtime.py   # Claude Agent SDK runner (structured output, per-agent effort/tools) + scripted runner
├── agents/stages.py    # the five stages: agent call → validation/re-prompt → side effects
├── agent05.py          # consolidation into 3 variations, request payload, decision rules
├── visual.py           # Fal.ai rendering, exact-size crop, text compositing, QC
├── checks.py           # integrity rules (point identities, fact_lock, must-include facts)
├── memory.py, payload_store.py   # learnings memory, content library, payload persistence
└── brox/
    ├── outbox.py       # idempotent request outbox: send, retry, crash reconciliation
    ├── monitor.py      # inbox monitor: verify sender, match reply, ingest attachments, bounces, auto-replies
    ├── timeouts.py     # reminders and response timeouts (on_timeout: hold | fallback)
    ├── attachments.py  # type check by content, size, malware scan (ClamAV), hashing, text extraction
    ├── tools.py        # Agent 05's tools: request status/send, get response, follow-up, store report
    ├── render.py       # request / reminder / follow-up emails from templates/
    ├── gmail_gateway.py, fake_gateway.py, gateway.py, mime.py
    └── service.py      # wiring + background worker
supabase/migrations/0001_init.sql   # generated from pipeline/db.py
```

### Develop

```bash
python3 -m venv .venv && . .venv/bin/activate
```

```bash
pip install -e ".[dev,gmail,postgres]"
```

```bash
pytest
```

```bash
python scripts/brox_smoke_test.py
```

Run the tests on Postgres as well (CI does both):

```bash
TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/dh_test pytest
```

### See the whole pipeline run (offline)

```bash
python -m pipeline.run demo --out var/demo
```

It runs all five stages with scripted agents, renders and composites 18 assets, emails three variations to a fake
mailbox, processes a simulated Brox AI reply, and saves the winner to the library (`var/demo/winner_*.png`).

### Run for real

```bash
pip install -e ".[live,gmail,postgres]"
```

```bash
python -m pipeline.run start --game-id 2026-12-11_NYK@BOS --hint final_buzzer
```

Needs `ANTHROPIC_API_KEY` (or an open-source model on Modal: see `docs/07-open-models.md`), `FIRECRAWL_API_KEY` (and Node.js for the Firecrawl MCP server), `FAL_KEY`, and the email
settings below. Run the worker alongside it: it delivers the email, watches for Brox AI's reply and resumes the run.

```bash
python -m pipeline.run worker --interval 60
```

### First live test (real agents, Firecrawl, Fal.ai; fake email, simulated Brox AI reply)

Nothing is emailed: the request goes to an in-memory mailbox and the script writes a reply labelled SIMULATED.

```bash
env -u ANTHROPIC_BASE_URL python scripts/live_run.py --preflight
```

```bash
env -u ANTHROPIC_BASE_URL python scripts/live_run.py --game-id 2026-12-11_SAS@BOS --hint final_buzzer --url https://www.foxsports.com/nba/in-season-tournament-championship-san-antonio-spurs-vs-boston-celtics-dec-11-2026-game-boxscore-107766 --out var/live
```

Results land in `var/live/summary.md` (the three variations, the winner, every agent call, render attempt, retry and
failure), `var/live/variations/` and `var/live/winner_*.png`.

### Run only the email worker (delivery, inbox monitor, timeouts)

```bash
cp config/brox.example.yaml config/brox.yaml
```

```bash
python scripts/gmail_authorize.py --client-secret client_secret.json --token secrets/gmail_token.json
```

```bash
GMAIL_TOKEN_FILE=secrets/gmail_token.json DATABASE_URL=postgresql+psycopg://... python -m pipeline.brox.service --interval 60
```

Validate the example payloads against the schemas:

```bash
pip install jsonschema referencing && python scripts/validate_examples.py
```
