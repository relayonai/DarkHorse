# 03 · Tool Integration Guides

> Code here is a **sketch** to fix the design. Check package names, method signatures and model IDs against
> each vendor's current docs when you implement. Keys always live in environment variables or a secret
> manager, never in prompts.

| Secret | Used by |
|---|---|
| `ANTHROPIC_API_KEY` | Claude Agent SDK (all agents) |
| `FIRECRAWL_API_KEY` | Poller + Firecrawl MCP (Agent 01) |
| `FAL_KEY` | `fal_render` tool (Agent 04) |
| `SUPABASE_URL`, `SUPABASE_SERVICE_KEY` | Storage, library, learnings |
| `BROX_STORAGE_STATE` (path to an encrypted file) | Brox.AI browser adapter (Agent 05) |

---

## 1. Claude Agent SDK (runtime for all 5 agents)
- Install `claude-agent-sdk` (Python). Docs: `code.claude.com/docs/en/agent-sdk`.
- For each agent, `pipeline/agents.py` builds an options object with: the system prompt (file contents from
  `agents/`), model `claude-opus-5-5`, effort (see architecture §5), `cwd` = `runtime/<agent>` (skills),
  MCP servers (external like Firecrawl and Playwright, plus an in-process server for our Python tools), and
  `allowed_tools` restricted to that agent's row.
- The orchestrator sends one prompt per stage: `"Run stage <X> for run_id=<id>, revision_cycle=<n>. Return only the JSON payload."`
- **Hooks:** add a pre-tool-use hook that logs every tool call with `run_id` and blocks any tool not on the
  agent's allowlist, and a post-run hook that records token usage to the `runs` table.

## 2. Firecrawl (Agent 01 + poller)
**Two ways in:**
1. **Poller (code):** Firecrawl Python SDK (`firecrawl-py`). Every 60–90 s during game windows, scrape each
   live game's scoreboard with a small JSON schema (`{state, period, clock, home_score, away_score, leaders[]}`).
   Run `detect_moment` rules in code. Only on a trigger, enqueue a run. Cheap and LLM-free.
2. **Agent 01 (MCP):** the Firecrawl MCP server (`npx -y firecrawl-mcp`, env `FIRECRAWL_API_KEY`) gives the
   agent scrape / map / search / extract tools. Agent 01 does the full, careful two-source extraction.

**Best practices**
- Always request **JSON output with a schema**. The box-score schema is a subset of `01_game_data.schema.json`.
- Live pages: use the scraper's wait or actions options so tables finish rendering.
- Keep `config/sources.yaml` with a primary (fastest), a secondary (clean tables) and a fallback per data type.
- Watch credit use per run in the `runs` table. Turn polling off outside game windows (from the day's schedule).

## 3. Fal.ai (Agent 04)
**Pattern:** generate **text-free backgrounds** → composite text with Pillow.

```python
# pipeline/tools/fal.py — sketch
import fal_client  # pip install fal-client ; reads FAL_KEY

TARGETS = {"1x1": (1080, 1080), "4x5": (1080, 1350), "9x16": (1080, 1920)}
GEN_SIZES = {"1x1": (1088, 1088), "4x5": (1088, 1360), "9x16": (1088, 1936)}  # multiples of 16, same ratio

def fal_render(model_id, prompt, negative_prompt, fmt, seed):
    w, h = GEN_SIZES[fmt]
    result = fal_client.subscribe(            # queue submit + wait for completion
        model_id,
        arguments={
            "prompt": prompt,
            "negative_prompt": negative_prompt,   # only if the model supports it
            "image_size": {"width": w, "height": h},
            "seed": seed,
            "num_images": 1,
        },
    )
    url = result["images"][0]["url"]
    path = download_and_fit(url, TARGETS[fmt])   # center-crop + resize to exact size, save to storage
    return {"storage_path": path, "fal_request_id": result.get("request_id")}
```

- **Models:** keep them in `config/fal_models.yaml`, by concept type, each with a fallback. Pick from Fal's
  catalog: a FLUX-class model for cinematic and photoreal scenes, an illustration or design model for graphic
  concepts. Check each model's supported sizes and parameters (some ignore `negative_prompt`).
- **Parallelism:** submit all 6 background jobs at once (async client or a thread pool). Use queue status or webhooks
  for long jobs.
- **Consistency:** one seed per concept across all 3 formats, and the same style block. Only the composition notes change.
- **Never** ask the model for text or numbers. Stats are always composited, so they are always exact.

## 4. Brox.AI (Agent 05): browser automation adapter

### 4.1 Why a browser
DarkHorse has a Brox.AI web account but no API or MCP access. Agent 05 therefore drives the web app
through a **scripted Playwright adapter**, the same clicks a person would make, behind one interface:

```python
# pipeline/tools/brox/adapter.py — interface every implementation follows
class BroxAdapter(Protocol):
    def check_session(self) -> dict: ...                        # {logged_in, account}
    def create_study(self, name, panel_spec, questions, variants) -> dict: ...   # {study_ref, dashboard_url}
    def start_study(self, study_ref) -> None: ...
    def poll_status(self, study_ref) -> dict: ...               # {state, progress}
    def fetch_results(self, study_ref) -> dict: ...             # {raw, normalized, screenshots, extraction}
```

`BroxBrowserAdapter` implements it today. When Brox.AI grants MCP or API access, add `BroxMCPAdapter` and
change one config line. Agent 05's prompt and tools stay the same.

### 4.2 One-time setup (a person does this once, ~30 min)
1. **Log in and save the session.** On a machine with a browser, run a small script that opens Brox.AI in headed
   Chromium, lets you log in (including 2FA), then saves the cookies with
   `context.storage_state(path="brox_state.json")`. Encrypt the file and store it as `BROX_STORAGE_STATE` on the server.
2. **Record the flow.** Run `playwright codegen <brox-app-url>` and click through one real study: create study →
   upload images + captions → choose the NBA-fan twin audience → add questions → start → open the results → export.
   Codegen writes the selectors. Copy them into `pipeline/tools/brox/selectors.yaml` (one key per step).
3. **Map the metrics.** Look at what the results dashboard shows (scores, rankings, percentages, verbatims) and
   fill in `config/brox_metric_map.yaml`, for example `"Would stop scrolling (%)" → stop_scroll, scale: pct_to_10`.
4. **Dry run.** Run a smoke test (`scripts/brox_smoke_test.py`, built in Phase 0): create a 2-image test study, fetch the results, keep the screenshots.

### 4.3 Runtime flow (what the tools do)

```python
# pipeline/tools/brox/browser.py — sketch
from playwright.sync_api import sync_playwright

class BroxBrowserAdapter:
    def __init__(self, state_path, selectors, base_url):
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.ctx = self.browser.new_context(storage_state=state_path, viewport={"width": 1440, "height": 900})
        self.page = self.ctx.new_page()
        self.s, self.base = selectors, base_url

    def check_session(self):
        self.page.goto(f"{self.base}/{self.s['home_path']}")
        return {"logged_in": self.page.locator(self.s["logged_in_marker"]).is_visible()}

    def create_study(self, name, panel_spec, questions, variants):
        p = self.page
        p.click(self.s["new_study_button"])
        p.fill(self.s["study_name_input"], name)
        for v in variants:                                # randomized order upstream
            p.set_input_files(self.s["image_upload_input"], v["asset_4x5_local_path"])
            p.fill(self.s["caption_input_last"], v["caption"])
        # ... audience selection from panel_spec, questions, save ...
        p.screenshot(path=f"{v['run_dir']}/brox/01_setup.png", full_page=True)
        return {"study_ref": self._read_study_id(), "dashboard_url": p.url}

    def fetch_results(self, study_ref):
        p = self.page
        p.goto(self._results_url(study_ref))
        with p.expect_download() as dl:                   # 1) preferred: export file
            p.click(self.s["export_button"])
        path = dl.value.path()
        # 2) fallback: scrape the results table ; 3) last resort: screenshots for vision reading
        ...
```

**Hardening rules**
- Every step waits for an explicit selector (no fixed sleeps), takes a screenshot on failure, and raises
  `selector_not_found(step)` so Agent 05 can try one Playwright-MCP fallback step.
- **One Brox job at a time** (the Judge queue is serialized), so two runs never fight over the same browser session.
- **Session health:** `check_session` at the start of every run. When logged out, use fallback mode and alert a person to
  repeat step 4.2.1. Expect this every few weeks, depending on Brox's session lifetime.
- **Version the selectors.** When `selector_drift` alerts happen, re-record with codegen and bump `selectors.yaml`.
- Keep raw exports and screenshots in Supabase Storage under `runs/<run_id>/brox/` for audit.
- **Ask Brox.AI for API/MCP access.** The browser adapter works but is the most fragile part of the system.

### 4.4 Playwright MCP fallback
Register the Playwright MCP server (`npx @playwright/mcp`) for Agent 05 only, with the same storage state. The
agent may use its `browser_*` tools for **one step** when a scripted step fails, for example if a button
moved. It must take screenshots and report `selector_drift`. This keeps runs going through small UI changes
without handing the whole flow to free-form navigation.

## 5. Content library (Supabase)

```sql
create table runs (
  run_id text primary key, game_id text not null, state text not null,
  revision_cycle int default 0, trigger jsonb, created_at timestamptz default now(),
  updated_at timestamptz default now(), cost jsonb, errors jsonb
);
create table payloads (            -- every handoff, validated
  run_id text references runs, stage text, revision_cycle int, body jsonb,
  created_at timestamptz default now(), primary key (run_id, stage, revision_cycle)
);
create table variants (
  variant_id text, run_id text references runs, revision_cycle int,
  copy jsonb, concept_id text, assets jsonb, qc jsonb, primary key (run_id, variant_id, revision_cycle)
);
create table judgments (
  run_id text references runs, revision_cycle int, decision jsonb, scorecards jsonb,
  brox_session jsonb, primary key (run_id, revision_cycle)
);
create table learnings (
  id bigserial primary key, pattern text, dimension text, outcome text, evidence text,
  confidence numeric, storyline_type text, times_confirmed int default 1,
  first_seen timestamptz default now(), last_seen timestamptz default now()
);
create table library (            -- the final output
  record_id text primary key, run_id text references runs, game_id text, variant_id text,
  hook text, caption text, hashtags text[], asset_1x1 text, asset_4x5 text, asset_9x16 text,
  weighted_score numeric, judged_by text, status text default 'ready',  -- ready | posted | archived
  created_at timestamptz default now()
);
```

- Storage bucket `content`: `runs/<run_id>/backgrounds/`, `runs/<run_id>/variants/`, `runs/<run_id>/brox/`.
- `library.status` stays `ready` until someone (or a later auto-poster) publishes it.
- The team browses the library in the Supabase dashboard, or later in a simple web gallery.
