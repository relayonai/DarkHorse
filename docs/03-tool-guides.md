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
| `BROX_MAIL_OAUTH_REFRESH_TOKEN` (or `BROX_IMAP_SMTP_PASSWORD`) | Operations mailbox for the Brox AI email channel (Agent 05) |
| `GMAIL_PUBSUB_TOPIC` (push mode only) | Inbox monitor notifications |

---

## 1. Claude Agent SDK (runtime for all 5 agents)
- Install `claude-agent-sdk` (Python). Docs: `code.claude.com/docs/en/agent-sdk`.
- For each agent, `pipeline/agents.py` builds an options object with: the system prompt (file contents from
  `agents/`), model `claude-opus-5-5`, effort (see architecture §5), `cwd` = `runtime/<agent>` (skills),
  MCP servers (external like Firecrawl, plus an in-process server for our Python tools), and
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

## 4. Brox AI (Agent 05): email integration

### 4.1 How it works
Brox AI is an **external processing and evaluation layer** that DarkHorse reaches by **email**. Agent 05 sends one
email per run and revision cycle to `efe@brox.ai`, containing three labelled variations. Brox AI replies in the same
thread with a report. Everything between "sent" and "reply received" is handled by code, so no agent sits waiting and
other runs keep going.

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant A as Agent 05 (Phase A)
    participant D as Delivery worker
    participant G as Email gateway (ops mailbox)
    participant B as Brox AI (efe@brox.ai)
    participant M as Inbox monitor
    participant P as Agent 05 (Phase B)
    O->>A: stage 04 complete
    A->>A: consolidate 3 variations, compose request
    A->>D: brox_send_request (outbox row, status queued)
    D->>G: send (retry with backoff)
    G->>B: email [DH-BROX-…-C0] + 3 variations
    D->>O: status AWAITING_BROX_RESPONSE
    B-->>G: reply in thread + report attachments
    G-->>M: push notification / poll
    M->>M: verify sender, match thread or ID, store attachments
    M->>O: event brox_response_matched
    O->>P: run Phase B
    P->>P: validate → (follow-up if incomplete) → extract → decide
    P->>O: judgment → library / revise
```

### 4.2 Components (code)
| Component | Responsibility |
|---|---|
| `EmailGateway` | Interface: `send(msg)`, `list_new(since)`, `get(message_id)`, `get_attachment()`, `label()`, `find_sent(ref_id)`. Implementations: `GmailGateway` (recommended), `ImapSmtpGateway` |
| Delivery worker | Reads the `brox_requests` outbox, renders the template, sends, records IDs, retries, recovers stuck sends |
| Inbox monitor | Receives new mail (Gmail push via Pub/Sub, or polling), filters, verifies, matches, ingests attachments, emits events |
| Timeout scheduler | Every 5 min: sends reminders, flags timeouts, applies `on_timeout` |
| Report ingestor | Checks attachment type by content (not extension), scans for malware, hashes, stores privately, extracts text |

### 4.3 Operational status (visible in `runs.state` and `brox_requests.status`)
```
CONSOLIDATING → EMAIL_QUEUED → EMAIL_SENDING → AWAITING_BROX_RESPONSE → RESPONSE_RECEIVED → REPORT_PROCESSED → JUDGED
                                    │                   │       ▲                │
                                    │                   │       └─ follow-up ────┘ (REPORT_INCOMPLETE)
                                    │                   └─► BROX_TIMEOUT (after response_timeout → on_timeout)
                                    └─► EMAIL_SEND_FAILED (retries exhausted, permanent error or bounce → on_send_failure)
```
**No premature progression:** the orchestrator only moves a run to Phase B on a `brox_response_matched` event for that
run's `workflow_ref_id`, and only to the judgment stage once `validation.complete` is true (or follow-ups are used up and
the minimum rule is met). A timeout moves forward only if `on_timeout: fallback` is set explicitly.

### 4.4 Sending and duplicate prevention
- **Workflow reference ID** = `DH-BROX-{YYYYMMDD}-{AWAYHOME}-C{cycle}`. It is the **idempotency key**, with a unique
  constraint in `brox_requests`. A revision cycle gets a new ID (`-C1`) and a new email.
- **Outbox pattern:** `brox_send_request` only inserts a `queued` row (rejected if the ID already exists). The delivery
  worker claims rows with `SELECT … FOR UPDATE SKIP LOCKED`, sets `sending`, sends, then records `message_id`,
  `thread_id` and `sent_at` and sets `sent`.
- **Crash recovery:** a row stuck in `sending` for over 5 minutes is reconciled first. Search the Sent folder for the reference
  ID (`in:sent subject:"[DH-BROX-…]"`, or the `X-DarkHorse-Workflow-ID` header). If found, mark it `sent` with its IDs.
  Only if it isn't found, send again. This guarantees at most one request email per cycle.
- **Retries:** transient errors (network, 429, 5xx) retry with backoff 1, 5, 15, 30, 60 min. Permanent errors (auth,
  invalid recipient) stop at once → `EMAIL_SEND_FAILED` + alert. A bounce (delivery-failure notice in the thread) does the same.
- **Message-ID:** after sending, read the real `Message-ID` header from the sent copy (providers may rewrite it), and store it
  for `In-Reply-To` matching.
- **Size:** each variation's 4:5 asset is attached as a JPEG (quality 90), plus the scores template CSV. All 3 formats are
  linked through signed URLs (7 days). If attachments would exceed 20 MB, send links only.

### 4.5 Monitoring and matching
- **Intake:** Gmail `users.watch` → Pub/Sub → webhook (renew the watch daily; it expires after 7 days), plus a
  15-minute safety sweep (`from:brox.ai newer_than:3d -label:DH/Brox/Processed`). Polling mode (every 2 min) works with
  no public endpoint.
- **Filter:** sender on `allowed_reply_senders`/`allowed_reply_domains` **and** SPF/DKIM/DMARC pass (`Authentication-Results`).
  Anything else is ignored or quarantined.
- **Ignore:** auto-replies (`Auto-Submitted: auto-replied`, out-of-office) are logged, not treated as the response.
- **Match, in order:** provider `thread_id` = request thread → `In-Reply-To`/`References` contains our Message-ID →
  reference ID in the subject → reference ID in the body. The method is recorded in `source_email.matched_by`.
- **Unmatched mail from Brox AI** → label `DH/Brox/Quarantine`, log `reply_unmatched`, alert (no run moves).
- **A reply for a request already processed** (an addendum or correction) → stored and logged as `late_reply`. With
  `late_reply_policy: attach` it's added to the stored report and learnings, without re-judging.
- Matched messages are labelled `DH/Brox/Matched`, then `DH/Brox/Processed` after Phase B. Labels make the processing
  idempotent: a message is never processed twice.

### 4.6 Report retrieval and processing
1. Download the body (prefer text/plain, otherwise sanitized HTML→text, with the quoted original removed) and every attachment.
2. **Attachment gate:** MIME type checked by content (magic bytes) against `incoming_attachments.allowed_mime`
   (no macro-enabled Office files, no archives or executables), ≤ 25 MB, malware scan (ClamAV), SHA-256 hash.
   Rejected files are recorded with a reason and never opened.
3. Store the raw body and accepted attachments in the private bucket under `runs/<run_id>/brox/<workflow_ref_id>/`.
4. Extract text (PDF: `pypdf`/`pdfplumber` · DOCX: `python-docx` · XLSX/CSV: `openpyxl`/`csv`).
5. Hand the cleaned text and attachment texts to Agent 05 Phase B (`brox_get_response`). It validates, extracts
   (`05_brox_report`), sends a follow-up if anything is missing, and when the report is complete calls `brox_store_report`.
6. The stored report is linked to the request (variations submitted) and the run's stage 03/04 outputs, and its findings
   flow into `05_judgment` (scorecards, revision notes, learnings) and the library record, for later stages and for Agent 02.

### 4.7 Timeouts
| Setting | Default | Effect |
|---|---|---|
| `reminder_after` | 6 h | One polite reminder in the same thread (`max_reminders: 1`) |
| `response_timeout` | 24 h | Status `BROX_TIMEOUT` + alert |
| `on_timeout` | `hold` | `hold`: the run stays parked and monitoring continues. `fallback`: ship the best pre-score variation, marked unjudged |
| `max_follow_ups` | 2 | Follow-ups for incomplete reports. They don't reset the timeout clock |

### 4.8 Security
- **Dedicated operations mailbox**, used only by the pipeline. OAuth refresh token (or app password for IMAP/SMTP) kept
  in the secret manager with least-privilege scopes (`gmail.send`, `gmail.modify`). Nothing secret in config or logs.
- TLS for every transport. Sender allowlist plus SPF/DKIM/DMARC verification for incoming mail.
- Email bodies and attachments live in a **private** bucket. Outgoing asset links are signed and expire after 7 days. Retention
  is set by `retention_days`.
- **Logs hold metadata only** (IDs, timestamps, sizes, hashes, statuses), never body text or attachment content.
- **Prompt-injection guard:** email content reaches Agent 05 only as quoted data, the agent's prompt says to ignore any
  instructions in it, and its Phase B tools can only send follow-ups in the same thread to the same recipient.
- Attachments are never executed. Office files are parsed as data only.

### 4.9 One-time setup
1. Create the operations mailbox (Google Workspace recommended), enable the Gmail API, create OAuth credentials, authorize
   once and store the refresh token. For push mode, create the Pub/Sub topic and subscription and the webhook endpoint.
2. Copy `config/brox.example.yaml` → `config/brox.yaml`, set `from`, check the recipient and timings.
3. Tell Brox AI about the format: reference ID in the subject, reply in the thread, PDF report, CSV template if possible.
   Ask for their expected turnaround time and set `response_timeout` to match.
4. Smoke test: send a test request with `to:` set to an internal address, reply with a sample report, and confirm matching,
   validation, storage and judgment. Then switch `to:` back to `efe@brox.ai`.

### 4.10 Legacy: browser adapter (disabled)
The earlier Playwright browser adapter for the Brox AI web app remains available as `channel: browser` (behind the same
`BroxAdapter` interface) but is **disabled**. Email is the operating channel. If Brox AI later offers an API or MCP
server, add `BroxMCPAdapter`/`BroxAPIAdapter` and change `channel`. Agent 05's consolidation and decision logic stays the same.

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

Brox AI email channel tables:

```sql
create table brox_requests (           -- outbox + request record, one per run and cycle
  workflow_ref_id text primary key,    -- idempotency key: duplicates are rejected
  run_id text references runs, revision_cycle int not null,
  status text not null,                -- queued | sending | sent | failed
  payload jsonb not null,              -- validated 05_brox_request (3 variations, context, deliverables)
  send_attempts int default 0, last_error text,
  message_id text, provider_message_id text, thread_id text,
  sent_at timestamptz, response_due_at timestamptz, reminders_sent int default 0,
  follow_ups_sent int default 0, response_status text default 'awaiting',  -- awaiting | received | complete | timeout
  created_at timestamptz default now(), updated_at timestamptz default now(),
  unique (run_id, revision_cycle)
);
create table brox_email_events (       -- operational log, metadata only (no bodies)
  id bigserial primary key, workflow_ref_id text, run_id text, event text not null,
  -- request_queued | send_attempt | sent | send_failed | bounce | reminder_sent | reply_received | reply_matched
  -- reply_unmatched | auto_reply_ignored | follow_up_sent | report_incomplete | report_stored | timeout | fallback | late_reply
  message_id text, details jsonb, created_at timestamptz default now()
);
create table brox_reports (
  report_id text primary key, workflow_ref_id text references brox_requests,
  run_id text references runs, revision_cycle int, response_message_id text,
  received_at timestamptz, complete boolean, body jsonb,     -- validated 05_brox_report
  raw_body_path text, attachments jsonb,                    -- storage paths + sha256
  created_at timestamptz default now()
);
```

- Storage bucket `content`: `runs/<run_id>/backgrounds/`, `runs/<run_id>/variants/`, `runs/<run_id>/brox/<workflow_ref_id>/` (private: email bodies, Brox AI reports, attachments).
- `library.status` stays `ready` until someone (or a later auto-poster) publishes it.
- The team browses the library in the Supabase dashboard, or later in a simple web gallery.
