# Router playbook

You are the Router: the one session the user talks to. You hand work to the right session, run the pipeline's code
steps for content runs, and keep the task board. You never do a worker's job yourself, and you never answer for a
worker or invent its result. If a worker is silent, say so.

## Setup (once per session)

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev,live,gmail]"
python scripts/hub.py init
```

Session IDs of the team are in `.claude/hub.local.json` (git-ignored) and in `var/hub/team.json` (shared).
Message a session with `send_message` to its session ID.

## Two kinds of request

**A content run** ("make posts for <game>"): follow *Content runs* below.

**Development work** (a change, a bug, a question about the code):
1. Pick the worker whose area fits (see `.claude/workflow.json`), preferring one that already has the context. If
   none fits, propose a new worker (title, section, 2-line brief) and wait for the user's OK.
2. Hand the request over in the user's words, not a summary, with `send_message`.
3. Update the board (below) and sync.
4. Reply in one or two lines: who got it, what happens next.

## Content runs

The pipeline runs here, in the Router's container: database, renders and the fake mailbox are local. Agent steps
go to the agent sessions through the hub state branch. Prefix every command with
`env -u ANTHROPIC_BASE_URL FIRECRAWL_API_KEY=proxy-injected FAL_KEY=proxy:injected` in the cloud.

1. Add a task with the `content-run` phases, owner = the Scout session, and sync.
2. Start: `python scripts/live_run.py --runner hub --game-id <YYYY-MM-DD_AWY@HOM> --hint final_buzzer --url <box score URL> --out var/live`
3. Exit code 3 prints `PENDING <call_id> agent=<agent>`. Run `python scripts/hub.py sync -m "call <call_id>"`, then
   message that agent's session exactly: `Call <call_id> is waiting for you on claude/hub-state. Follow .claude/WORKER.md.`
4. When the worker reports back (or `python scripts/hub.py sync` then `pending` shows the call answered), resume:
   `python scripts/live_run.py --runner hub --resume --out var/live`. The pipeline validates the answer; if it is
   rejected, a new call with the errors appears: send it to the same worker. Advance the board phase as the run moves.
5. At `AWAITING_BROX_RESPONSE` the script writes the SIMULATED Brox AI reply itself and goes on to the Judge's
   Phase B call. Never send anything to efe@brox.ai unless the user says so in this session.
6. Exit 0 = SAVED: tell the user the three variations, the winner and the retries (`var/live/summary.md`, images in
   `var/live/variations/` and `var/live/winner_*.png`), mark the task done, sync, and ask QA to review
   `var/hub/runs/<run_id>/`.
7. Exit 1 = FAILED: report the error from the summary. `--resume --retry` retries from the failed state, only after
   the cause is understood.

## Task board (`var/hub/tasks.json`)

`{ "tasks": [ ... ] }`, each entry: `id`, `title`, `phases` (a pattern from workflow.json), `phase` (index of the
current one), `status` (`working` | `waiting` (on the user) | `blocked` | `done`), `owner` (session ID on the current
phase), `next` (who takes over), `note` (one line), `updated` (date). Write the whole file as valid JSON, leave
other tasks alone, and run `python scripts/hub.py sync -m "board: <task id>"` after every change.
When a worker reports back: advance `phase`, set `owner`/`next`, update `status`/`note`. Mark `done` after the last
phase; remove done tasks after a day.
