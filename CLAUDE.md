# DarkHorse

NBA fan content engine: five Claude agents turn a finished NBA game into three Instagram variations. Brox AI judges
them by email (digital twins of fans) and the winner goes to a content library. Design docs are in `docs/`, agent
briefs in `agents/`, code in `pipeline/`.

## Run and test

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev,live,gmail]"
pytest                                   # SQLite; TEST_DATABASE_URL=postgresql+psycopg://... for Postgres
python scripts/validate_examples.py      # examples match schemas/
python scripts/generate_schema_sql.py --check   # supabase migration matches pipeline/db.py
python scripts/build_voice_bank.py --check      # Voice prompt's caption bank matches agents/03-voice-caption-bank.json
python scripts/voice_check.py                   # live: Agent 03 alone on the worked-example brief (needs ANTHROPIC_API_KEY)
python -m pipeline.run demo --out var/demo      # offline end-to-end run
python scripts/live_run.py --offline --game-id 2026-12-11_NYK@BOS --out var/offline-check
```

Live runs (`scripts/live_run.py`): `--runner api` uses the Claude Agent SDK on `ANTHROPIC_API_KEY`; `--runner hub`
has the agents played by Claude sessions (Agent Hub, below). In the cloud environment prefix commands with
`env -u ANTHROPIC_BASE_URL FIRECRAWL_API_KEY=proxy-injected FAL_KEY=proxy:injected` (the proxy adds the real keys).

Showcase site (Vercel project `darkhorse`, shared by link only: keep its address out of this public repo): the page is `docs/pipeline-ui.html`.
`python scripts/build_site.py var/<run>` fills in a finished run and writes `var/site`; deploy only that folder
(`cd var/site && npx vercel deploy --prod`), never the repository.

## Folder map

| Path | What |
|---|---|
| `agents/0N-*.md` | System prompts (briefs) of Scout, Strategist, Voice, Designer (+ 04b, its image check), Judge |
| `schemas/`, `examples/` | JSON contracts for every handoff, with worked examples |
| `pipeline/orchestrator.py` | Run state machine, revisions, fallbacks, resume |
| `pipeline/agents/` | `runtime.py` (API, hub and scripted runners), `stages.py` (the five stages) |
| `pipeline/checks.py` | Integrity rules: points identity, line scores, fact_lock, must-include facts |
| `pipeline/visual.py` | Fal.ai rendering, exact-size crops, text compositing, QC |
| `pipeline/agent05.py`, `pipeline/brox/` | Judge logic, Brox AI email channel (outbox, monitor, timeouts) |
| `config/`, `templates/` | Pipeline, Fal.ai model and Brox AI settings; email templates |
| `scripts/` | `live_run.py`, `hub.py`, smoke test, schema tools, Gmail auth |

## House rules

- Never put keys in files, commits, logs or chat. Never email efe@brox.ai unless the user says so in that session;
  test runs use the fake mailbox and a reply labelled SIMULATED.
- Every number must come from a scraped source; scrape game pages fresh (`maxAge: 0`), check the page text.
- Text and stats on images are composited by code, never generated. Code validates every agent output.
- Keep `supabase/migrations/0001_init.sql` generated from `pipeline/db.py` (`scripts/generate_schema_sql.py`).
- Run `pytest` before saying a change works. Commit only when the user asks. Short replies.

## Agent Hub (several Claude sessions as one team)

- Team setup: `.claude/workflow.json`. Router playbook: `.claude/ROUTER.md`. Agent sessions: `.claude/WORKER.md`.
- Shared state lives on branch `claude/hub-state`, checked out at `var/hub` (`python scripts/hub.py init`):
  `tasks.json` (board), `IDEAS.md`, `calls/` and `answers/` (agent calls), `runs/` (summaries, images).
- `python scripts/hub.py sync -m "..."` after every change to `var/hub`; `pending`, `show`, `check` for agent calls.
