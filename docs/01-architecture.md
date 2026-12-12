# 01 · System Architecture & Tech Stack

## 1. What the system does
Live NBA game → verified data → storyline → **6 content variations** (3 copy angles × 2 visual concepts,
each in 1:1, 4:5 and 9:16) → judged by **Brox.AI digital twins of NBA fans** → the winner and its full
evidence are saved to the **content library**. No human in the loop. Learnings from every verdict feed
the next run.

## 2. Architecture diagram

```mermaid
flowchart LR
    subgraph Trigger
        P[Poller<br/>deterministic Python<br/>Firecrawl every 60-90s] -->|threshold crossed| Q[(Run queue)]
    end
    Q --> O{{Orchestrator<br/>Python state machine}}
    O --> A1[01 Scout<br/>Firecrawl MCP]
    A1 -->|01_game_data| A2[02 Strategist<br/>stats history + learnings]
    A2 -->|02_copy_brief| A3[03 Voice]
    A2 -->|02_visual_brief| A4[04 Designer<br/>Fal.ai + Pillow]
    A3 -->|03_copy_variants| A4
    A4 -->|04_content_variants| A5[05 Judge<br/>Brox.AI via Playwright]
    A5 -->|mode = revise<br/>max 2 cycles| A2
    A5 -->|mode = winner / fallback| L[(Content library<br/>Supabase Postgres + Storage)]
    A5 -->|learnings| M[(Learnings memory)]
    M --> A2
    M --> A3
```

**Where the LLM is used and where it isn't.** Agents 01–05 are Claude agents. Everything that has to be
reliable and cheap is plain code: the poller, the orchestrator, schema validation, Fal.ai job handling,
text compositing, the Brox.AI browser script, and library writes. The agents decide; the code executes.

## 3. Tech stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Matches the SDKs for Claude Agent SDK, Firecrawl, Fal.ai, Playwright and Supabase |
| Agent runtime | **Claude Agent SDK (Python)**, `claude-agent-sdk` | Built-in agent loop, MCP client, skills, subagents, hooks. You host it. Docs: `code.claude.com/docs/en/agent-sdk` |
| Model | `claude-opus-5-5` for all five agents, with effort tuned per agent (§5) | Highest quality. Effort is the cost lever (lower it per agent before switching models) |
| Orchestration | Plain Python state machine (`pipeline/orchestrator.py`) + a job queue | Deterministic control of the revision loop. Every step retryable and logged |
| Queue / scheduling | Redis + RQ (or Postgres-backed `procrastinate`) · APScheduler for the poller | Simple, one VM. Swap for Cloud Tasks / SQS later |
| Scraping | **Firecrawl** (MCP server for Agent 01; Python SDK for the poller) | Renders JavaScript-heavy live scoreboards and returns schema-shaped JSON |
| Image generation | **Fal.ai** (`fal-client`), text-free backgrounds | Fast queue API and many models. Text is composited by code, so stats are always exact |
| Compositing | Pillow + bundled fonts | Pixel-exact overlays, safe zones, contrast checks |
| Fan judging | **Brox.AI web app via Playwright** (scripted adapter) + Playwright MCP fallback | No API/MCP access yet. The adapter interface lets you switch to MCP/API later without touching Agent 05 |
| Storage / library | **Supabase**: Postgres (runs, variants, judgments, learnings, library) + Storage bucket (images, Brox exports, screenshots) | One managed backend. Easy dashboard for the team to browse the library |
| Observability | Structured JSON logs per run + `runs` table. Optional OpenTelemetry later | Every input, output, prompt, score and cost is traceable by `run_id` |
| Hosting | One Docker container on a small VM (2 vCPU / 4 GB RAM; Chromium needs memory) | Playwright needs a persistent browser profile, which is easiest on a VM |

## 4. Repository layout (target)

```
darkhorse/
├── agents/                    # system prompts (this design package)
├── schemas/                   # JSON Schemas for every handoff
├── examples/                  # worked-example payloads (validated)
├── config/
│   ├── pipeline.yaml          # N_ANGLES, N_CONCEPTS, THRESHOLD, MAX_REVISIONS, timeouts
│   ├── triggers.yaml          # moment thresholds
│   ├── sources.yaml           # primary/secondary/fallback stat sources
│   ├── teams.yaml             # names, abbreviations, hex colors, fanbase segment names
│   ├── panel.yaml             # Brox segment weights + metric weights
│   ├── fal_models.yaml        # model id per concept type + fallbacks
│   └── brox_metric_map.yaml   # Brox dashboard fields → our 5 metrics
├── runtime/                   # one working dir per agent (isolates skills)
│   ├── scout/.claude/skills/...
│   ├── strategist/.claude/skills/...
│   ├── voice/.claude/skills/...
│   ├── designer/.claude/skills/...
│   └── judge/.claude/skills/...
├── pipeline/
│   ├── orchestrator.py        # state machine + run loop
│   ├── poller.py              # deterministic trigger detection
│   ├── agents.py              # build ClaudeAgentOptions per agent, call query()
│   ├── tools/                 # in-process SDK MCP tools (Python functions)
│   │   ├── payloads.py        # read_run_payload, validate_payload
│   │   ├── fal.py             # fal_render
│   │   ├── compose.py         # compose_overlay, image_inspect
│   │   ├── library.py         # library_save, learnings_query/write
│   │   └── brox/
│   │       ├── adapter.py     # BroxAdapter interface
│   │       ├── browser.py     # BroxBrowserAdapter (Playwright)
│   │       └── selectors.yaml # recorded selectors, versioned
│   └── storage.py             # Supabase client
├── scripts/validate_examples.py
└── tests/
```

## 5. Agent runtime configuration

Each agent is one Claude Agent SDK `query()` call that the orchestrator makes. Options per agent:

| Agent | `system_prompt` | effort | MCP servers / tools | Skills dir (`cwd`) |
|---|---|---|---|---|
| 01 Scout | `agents/01-scout.md` | low | Firecrawl MCP · `validate_payload` | `runtime/scout` |
| 02 Strategist | `agents/02-strategist.md` | high | `read_run_payload`, `stats_history_lookup`, `learnings_query`, `validate_payload` | `runtime/strategist` |
| 03 Voice | `agents/03-voice.md` | high | `read_run_payload`, `learnings_query`, `validate_payload` | `runtime/voice` |
| 04 Designer | `agents/04-designer.md` | medium | `read_run_payload`, `fal_render`, `compose_overlay`, `image_inspect`, `validate_payload` | `runtime/designer` |
| 05 Judge | `agents/05-judge.md` | medium | `brox_*` tools, Playwright MCP (fallback), `validate_payload` | `runtime/judge` |

Implementation notes:
- **Allowlist tools per agent** (`allowed_tools`), and turn off the built-in file-write and Bash tools for
  agents that don't need them. An agent should only be able to call what's in its row.
- **Skills isolation:** give each agent its own `cwd` with its own `.claude/skills/`, and load project settings
  so the SDK discovers them. This stops the Designer from seeing the Judge's skills.
- **Custom tools** are Python functions registered as an in-process SDK MCP server, so Fal.ai, Pillow,
  Supabase and Playwright calls run as normal Python with your credentials. The model never sees API keys.
- **Structured output:** each agent ends with the JSON payload. The orchestrator validates it against the
  schema. On failure it re-prompts once with the validation errors, then fails the stage.
- **Effort:** set it from the table above through the SDK's model and effort settings. Lower effort per agent
  before considering a cheaper model, and measure quality first.
- Check exact option names against the current Agent SDK docs before you implement. This document fixes the
  design, not the SDK's API.

## 6. Orchestrator state machine

```
TRIGGERED → COLLECTING → BRIEFING → WRITING → DESIGNING → JUDGING ─┬→ SAVED (winner)
                              ▲                                    ├→ SAVED (fallback)
                              └──────────── REVISING ◄─────────────┘ (mode=revise, cycle < MAX)
any state ── unrecoverable error ──→ FAILED (alert + partial artifacts kept)
```

- State is stored in the `runs` table after every transition, so a crash resumes from the last completed stage.
- **Revision cycle:** only the dimensions named in `revision_notes` are regenerated. If the note targets the
  Designer only, Agents 02 and 03 aren't re-run, and the copy is reused.
- **Concurrency:** many games can run at once through stages 01–04. The Judge stage is **serialized** (one Brox
  browser session at a time) through a dedicated queue.

## 7. Latency budget (target: trigger → library ≤ 20 min)

| Stage | Target | Notes |
|---|---|---|
| Poller detects trigger | ≤ 90 s | Polling interval during live games |
| 01 Scout | 1–2 min | Two sources, JSON extraction |
| 02 Strategist | 1–2 min | effort high |
| 03 Voice | ~1 min | |
| 04 Designer | 2–4 min | 6 Fal jobs in parallel + 18 local composites + QC |
| 05 Judge | 8–12 min | Most of this is Brox.AI processing time. Timeout → fallback |
| **Total** | **~15–20 min** | Each revision cycle adds ~12–18 min |

## 8. Reliability & error handling

| Failure | Detection | Response |
|---|---|---|
| Source blocked / empty | Firecrawl error or empty table | Retry with backoff → fallback source → `status: partial` |
| Stat conflict between sources | `conflicts[]` non-empty | Primary value used. The fact is marked unverified and can't be `must_include` |
| Agent output fails schema | `validate_payload` | One re-prompt with errors → stage fails |
| Fal.ai job fails / times out | Queue status | Retry with new seed ×2 → fallback model |
| QC fails after re-renders | `qc.passed: false` | Variant excluded from judging. If fewer than 2 variants remain, fail the run |
| Brox.AI logged out | `brox_check_session` | `mode: fallback` + alert a human to log in again |
| Brox.AI layout changed | `selector_not_found` | One Playwright-MCP fallback step → `selector_drift` alert |
| Brox.AI timeout | > `BROX_TIMEOUT` | `mode: fallback`. The study ref is kept so results can be attached later |
| Process crash | Run stuck in a non-terminal state | Resume from the last persisted stage |

## 9. Cost model (per run, default 6 variants)
Fill these in with your actual rates:

```
cost_per_run ≈ Σ_agents (input_tokens × $in + output_tokens × $out)      # Claude, see the runs table
             + firecrawl_credits_per_run × $credit                       # ~2–6 scrapes + poller share
             + 6 × fal_price_per_image (per chosen model)                # backgrounds only, not 18
             + brox_cost_per_study (per plan)
```

Biggest levers: `N_CONCEPTS` (drives Fal.ai renders), `N_ANGLES × N_CONCEPTS` (drives Brox study
size), and effort per agent. Rendering text-free backgrounds once and compositing every copy variant on
top cuts Fal.ai spend by 3× compared with rendering every variant.
