"""First live test run: real Claude agents, Firecrawl and Fal.ai; local SQLite, local files, FAKE email.

Nothing is emailed. The Brox AI request goes to an in-memory mailbox addressed to a simulated reviewer
(not efe@brox.ai), and this script writes the Brox AI reply itself, as `pipeline.run demo` does. The reply is
labelled SIMULATED and ranks the three variations by Agent 05's own pre-scores, so it says nothing about how real
fans would react. Everything else is live.

    env -u ANTHROPIC_BASE_URL FIRECRAWL_API_KEY=... FAL_KEY=... python scripts/live_run.py --preflight
    env -u ANTHROPIC_BASE_URL FIRECRAWL_API_KEY=... FAL_KEY=... python scripts/live_run.py \\
        --game-id 2026-12-11_SAS@BOS --hint final_buzzer --url URL [--url URL] --out var/live

Output in --out: darkhorse.db, blobs/, variations/ (the 3 emailed variations, all formats), winner_*.png,
email_request.eml, summary.json and summary.md (variations, winner, every agent call, render attempt,
retry and failure).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import state  # noqa: E402
from pipeline.agents.runtime import AgentCall, AgentResult, ClaudeAgentRunner  # noqa: E402
from pipeline.agents.stages import Stages  # noqa: E402
from pipeline.brox.fake_gateway import FakeGateway  # noqa: E402
from pipeline.brox.gateway import Attachment  # noqa: E402
from pipeline.brox.render import SCORE_COLUMNS  # noqa: E402
from pipeline.brox.service import build_service  # noqa: E402
from pipeline.config import BroxEmailConfig, load_env_file, load_pipeline_config  # noqa: E402
from pipeline.db import create_all, make_engine  # noqa: E402
from pipeline.memory import library_records  # noqa: E402
from pipeline.orchestrator import Orchestrator  # noqa: E402
from pipeline.payload_store import load_payload  # noqa: E402
from pipeline.state import events_for  # noqa: E402
from pipeline.storage import LocalBlobStore  # noqa: E402
from pipeline.visual import FalRenderer, RenderError  # noqa: E402

SIM_REVIEWER = "brox-sim@darkhorse.example"   # never a real address: the fake gateway cannot send anyway
SIM_SCORES = (8.1, 7.4, 6.6)                    # by pre-score rank; the top one clears the 7.0 threshold
REJECTED_MARK = "Your previous output was rejected."
log = logging.getLogger("darkhorse.live")


# --- recording wrappers ----------------------------------------------------------------------------

class RecordingRunner:
    """Wraps the real agent runner and records every call: agent, phase, re-prompt, cost, turns, time, error."""

    def __init__(self, inner):
        self.inner, self.calls = inner, []

    def run(self, call: AgentCall) -> AgentResult:
        rec: dict[str, Any] = {"agent": call.agent, "task": call.task.split("\n")[0][:90],
                               "retry_after_rejection": REJECTED_MARK in call.task}
        if rec["retry_after_rejection"]:
            rec["rejected_for"] = [ln[2:] for ln in call.task.split(REJECTED_MARK, 1)[1].splitlines()
                                   if ln.startswith("- ")][:20]
        start = time.time()
        try:
            res = self.inner.run(call)
            rec.update(ok=True, cost_usd=res.cost_usd, turns=res.turns)
            return res
        except Exception as exc:  # noqa: BLE001 - recorded, then re-raised for the orchestrator
            rec.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:600])
            raise
        finally:
            rec["seconds"] = round(time.time() - start, 1)
            self.calls.append(rec)
            log.info("agent call %s", json.dumps(rec, default=str))


class RecordingRenderer:
    """Wraps FalRenderer and records every attempt, so model fallbacks and re-renders are visible."""

    def __init__(self, inner):
        self.inner, self.attempts = inner, []

    def render(self, model_id, prompt, negative_prompt, size, seed):
        rec: dict[str, Any] = {"model": model_id, "size": list(size), "seed": seed}
        start = time.time()
        try:
            data, req_id = self.inner.render(model_id, prompt, negative_prompt, size, seed)
            rec.update(ok=True, fal_request_id=req_id)
            return data, req_id
        except RenderError as exc:
            rec.update(ok=False, error=str(exc), transient=exc.transient)
            raise
        finally:
            rec["seconds"] = round(time.time() - start, 1)
            self.attempts.append(rec)
            log.info("render %s", json.dumps(rec, default=str))


class WarningCollector(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.records: list[str] = []

    def emit(self, record):
        self.records.append(f"{record.levelname} {record.name}: {record.getMessage()}"[:800])


# --- checks ------------------------------------------------------------------------------------------

def check_env() -> list[str]:
    problems = [f"{k} is not set" for k in ("ANTHROPIC_API_KEY", "FIRECRAWL_API_KEY", "FAL_KEY") if not os.environ.get(k)]
    if os.environ.get("ANTHROPIC_BASE_URL"):
        problems.append("ANTHROPIC_BASE_URL is set: run with `env -u ANTHROPIC_BASE_URL` so the agents use ANTHROPIC_API_KEY")
    return problems


def http(url: str, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(400).decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(400).decode(errors="replace")


def anthropic_key_status() -> int:
    """HTTP status of a key-only request: 200 means ANTHROPIC_API_KEY itself is valid."""
    return http("https://api.anthropic.com/v1/models", {"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                                                        "anthropic-version": "2023-06-01"})[0]


def preflight(pcfg) -> int:
    ok = True
    code = anthropic_key_status()
    print(f"anthropic api key : HTTP {code}")
    ok &= code == 200
    code, body = http("https://api.firecrawl.dev/v2/team/credit-usage",
                      {"Authorization": f"Bearer {os.environ['FIRECRAWL_API_KEY']}"})
    credits = json.loads(body).get("data", {}).get("remainingCredits") if code == 200 else None
    print(f"firecrawl         : HTTP {code}, remaining credits {credits}")
    ok &= code == 200
    if ok:   # one tiny structured-output call through the Agent SDK (same path as the agents)
        runner = ClaudeAgentRunner(pcfg.agents, runtime_dir=ROOT / "var" / "preflight")
        call = AgentCall("scout", "Preflight check: return status 'ok' and today's date as you understand it.",
                         {"check": "preflight"}, {"type": "object", "properties": {"status": {"type": "string"},
                                                  "date": {"type": "string"}}, "required": ["status"]})
        try:
            res = runner.run(call)
            print(f"agent sdk         : ok {res.data} cost ${res.cost_usd} turns {res.turns}")
        except Exception as exc:  # noqa: BLE001
            print(f"agent sdk         : FAILED {type(exc).__name__}: {exc}"[:600])
            ok = False
    return 0 if ok else 1


# --- simulated Brox AI reply ------------------------------------------------------------------------

def simulated_reply(request: dict) -> tuple[str, list[Attachment], list[str]]:
    """A complete, clearly labelled SIMULATED report. Ranking = Agent 05's pre-score order."""
    pre = request["consolidation"]["pre_scores"]
    ranked = sorted(request["variations"], key=lambda v: -pre[v["variant_id"]])
    ranking = [v["label"] for v in ranked]
    segments = [s["segment"] for s in request["context"]["requested_panel"]]
    rows, lines = [], []
    for v, score in zip(ranked, SIM_SCORES):
        m = {"stop_scroll": score + 0.4, "share_intent": score + 0.2, "comment_intent": score,
             "save_intent": score - 0.9, "clarity": score + 0.1}
        share = {8.1: 0.48, 7.4: 0.32, 6.6: 0.20}[score]
        rows.append([v["label"], score] + [round(m[k], 2) for k in SCORE_COLUMNS[2:7]] + [share])
        seg = ", ".join(f"{s} {round(score + d, 1)}" for s, d in zip(segments, (0.5, -0.6, 0.1, -0.3, 0.3)))
        lines += [f"{v['label']}: overall {score}/10 (first choice for {int(share * 100)}% of the panel)",
                  f"  Segment scores: {seg}",
                  f"  Strengths: the hook \"{v['hook']}\" is read in under two seconds; the image supports it.",
                  "  Weaknesses: lower save intent than share intent; the stat line is small on the 9:16 format.",
                  f"  Verbatims: [{segments[0]}] \"Sending this to the group chat.\" "
                  f"[{segments[1]}] \"Annoying, but I'd comment.\"", ""]
    buf = io.StringIO()
    csv.writer(buf).writerows([SCORE_COLUMNS] + rows)
    body = "\n".join([
        "SIMULATED REPLY: written by scripts/live_run.py, not by Brox AI. No fans or digital twins evaluated these.",
        "",
        f"Hi team, our evaluation of {request['workflow_ref_id']} is below, with the scores template attached.",
        "",
        f"Ranking: {', '.join(ranking)}. Recommended winner: {ranking[0]}.",
        f"Panel: {len(segments) * 20} twins, {', '.join(f'{s} 20' for s in segments)}.",
        "",
        *lines,
        "Conclusions: the strongest hook paired with the clearest visual wins; keep stat lines large enough to read "
        "on 9:16; rivalry framing drives comments from the losing fanbase.",
        "Recommendations: lead with the moment, keep one number on the image, test a reply-bait caption next time.",
        "",
        "Efe (simulated)",
    ])
    att = Attachment(f"{request['workflow_ref_id']}_scores.csv", "text/csv", buf.getvalue().encode())
    return body, [att], ranking


# --- main --------------------------------------------------------------------------------------------

def copy_assets(blobs: LocalBlobStore, assets: list[dict], dest: Path, stem: str) -> list[str]:
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for a in assets:
        target = dest / f"{stem}_{a['format']}.png"
        shutil.copy(blobs._full(a["storage_path"]), target)
        out.append(str(target.relative_to(ROOT)) if target.is_relative_to(ROOT) else str(target))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preflight", action="store_true", help="check keys, Anthropic, Firecrawl and the Agent SDK, then exit")
    ap.add_argument("--game-id")
    ap.add_argument("--hint", default="final_buzzer")
    ap.add_argument("--url", action="append", default=[], help="source URL for Agent 01 (repeatable)")
    ap.add_argument("--out", default="var/live")
    ap.add_argument("--offline", action="store_true",
                    help="test this script's plumbing: scripted agents (worked example) and stand-in renders, no keys")
    args = ap.parse_args()
    load_env_file(ROOT / ".env")
    problems = [] if args.offline else check_env()
    if problems:
        print("Cannot start:\n- " + "\n- ".join(problems))
        return 2
    pcfg = load_pipeline_config(ROOT / "config" / "pipeline.yaml")
    if pcfg.agents.provider != "claude":
        print(f"config/pipeline.yaml agents.provider is {pcfg.agents.provider!r}; this test run expects 'claude'")
        return 2
    if args.preflight:
        return preflight(pcfg)
    if not args.game_id:
        ap.error("--game-id is required (e.g. 2026-12-11_SAS@BOS)")
    if not args.offline and (code := anthropic_key_status()) != 200:
        print(f"Cannot start: ANTHROPIC_API_KEY was rejected by api.anthropic.com (HTTP {code})")
        return 2

    out = (ROOT / args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(out / "run.log")])
    warnings = WarningCollector()
    logging.getLogger().addHandler(warnings)

    engine = make_engine(f"sqlite:///{out / 'darkhorse.db'}")
    create_all(engine)
    blobs, gw = LocalBlobStore(out / "blobs"), FakeGateway()
    cfg = BroxEmailConfig(sender="ops@darkhorse.example", to=SIM_REVIEWER, provider="fake",
                          allowed_reply_senders=(SIM_REVIEWER,), malware_scan=False)
    assert isinstance(gw, FakeGateway) and cfg.to == SIM_REVIEWER   # no real email, ever
    holder: dict = {}
    brox = build_service(engine, cfg, gw, blobs, on_matched=lambda r, i: holder["o"].on_brox_matched(r, i))
    if args.offline:
        from pipeline.run import demo_runner
        from pipeline.visual import FakeRenderer
        runner, renderer = RecordingRunner(demo_runner()), RecordingRenderer(FakeRenderer())
        stages = Stages(pcfg, runner, blobs, renderer, brox, engine, mcp_web={})
    else:
        runner = RecordingRunner(ClaudeAgentRunner(pcfg.agents, runtime_dir=out / "runtime"))
        renderer = RecordingRenderer(FalRenderer(pcfg.fal_timeout_seconds))
        stages = Stages(pcfg, runner, blobs, renderer, brox, engine)
    orch = Orchestrator(engine, stages)
    holder["o"] = orch

    started = time.time()
    summary: dict[str, Any] = {"game_id": args.game_id, "hint": args.hint, "source_urls": args.url,
                               "email": "fake gateway, simulated reviewer; nothing sent", "replies_simulated": 0}
    rid = orch.start_run(args.game_id, args.hint, args.url)
    summary["run_id"] = rid
    result = orch.advance(rid)
    summary["state_after_stages"] = result

    replies = 0
    while orch.run(rid)["state"] == state.AWAITING_BROX_RESPONSE and replies <= cfg.max_follow_ups:
        cycle = orch.run(rid)["revision_cycle"]
        request = load_payload(engine, rid, "05_request", cycle)
        sent = brox.outbox.get(request["workflow_ref_id"])
        if replies == 0 or not summary.get("variations"):
            (out / "email_request.eml").write_bytes(gw.last_sent().as_bytes())
            summary["variations"] = [{
                "label": v["label"], "variant_id": v["variant_id"], "pre_score": request["consolidation"]["pre_scores"][v["variant_id"]],
                "approach": v["approach"], "hook": v["hook"], "caption": v["caption"], "hashtags": v["hashtags"],
                "overlay": v["overlay"], "facts_used": v["facts_used"],
                "files": copy_assets(blobs, v["assets"], out / "variations", f"{v['label'].replace(' ', '_')}_{v['variant_id']}"),
            } for v in request["variations"]]
            summary["request_subject"] = gw.last_sent()["Subject"]
        body, atts, ranking = simulated_reply(request)
        summary["simulated_ranking"] = ranking
        gw.deliver(sender=f"Efe (simulated) <{SIM_REVIEWER}>", subject=f"Re: {request['email']['subject']}",
                   thread_id=sent["thread_id"], body=body, attachments=atts)
        replies += 1
        summary["replies_simulated"] = replies
        brox.tick()     # inbox monitor matches the reply -> orchestrator runs Phase B -> judgment -> library

    run = orch.run(rid)
    summary.update(final_state=run["state"], revision_cycle=run["revision_cycle"], run_errors=run["errors"],
                   minutes=round((time.time() - started) / 60, 1))
    judgment = load_payload(engine, rid, "05", run["revision_cycle"])
    if judgment:
        summary["decision"] = judgment["decision"]
        summary["scorecards"] = [{k: c.get(k) for k in ("rank", "label", "variant_id", "weighted_score", "score_source",
                                                        "loss_diagnosis")} for c in judgment["scorecards"]]
        summary["learnings"] = judgment.get("learnings")
    recs = library_records(engine)
    if recs:
        rec = recs[0]
        summary["library_record"] = {k: rec[k] for k in ("record_id", "variant_id", "hook", "caption", "hashtags",
                                                         "weighted_score", "judged_by", "status")}
        winner = []
        for fmt in ("1x1", "4x5", "9x16"):
            target = out / f"winner_{fmt}.png"
            shutil.copy(blobs._full(rec[f"asset_{fmt}"]), target)
            winner.append(str(target.relative_to(ROOT)))
        summary["winner_files"] = winner
    stage04 = None
    for c in range(run["revision_cycle"], -1, -1):
        stage04 = stage04 or load_payload(engine, rid, "04", c)
    if stage04:
        summary["variants_rendered"] = [{"variant_id": v["variant_id"], "qc_passed": v["qc"]["passed"],
                                         "failed_checks": [k for k, ok in v["qc"]["checks"].items() if not ok]}
                                        for v in stage04["variants"]]
        summary["backgrounds"] = [{k: b[k] for k in ("concept_id", "format", "model_id", "fal_request_id")}
                                  for b in stage04["backgrounds"]]
    summary["agent_calls"] = runner.calls
    summary["agent_cost_usd"] = round(sum(c.get("cost_usd") or 0 for c in runner.calls), 4)
    summary["render_attempts"] = renderer.attempts
    summary["retries"] = {
        "agent_reprompts": [c for c in runner.calls if c["retry_after_rejection"]],
        "agent_failures": [c for c in runner.calls if not c["ok"]],
        "render_failures": [a for a in renderer.attempts if not a["ok"]],
        "follow_up_emails": max(replies - 1, 0),
    }
    ref = (load_payload(engine, rid, "05_request", run["revision_cycle"]) or {}).get("workflow_ref_id")
    summary["email_events"] = events_for(engine, ref) if ref else []
    summary["warnings"] = warnings.records
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    (out / "summary.md").write_text(render_markdown(summary))
    print(render_markdown(summary))
    return 0 if run["state"] == state.SAVED else 1


def render_markdown(s: dict) -> str:
    L = [f"# Live test run: {s['game_id']}", "",
         f"- Run `{s.get('run_id')}`: final state **{s.get('final_state')}** after {s.get('minutes')} min, "
         f"revision cycle {s.get('revision_cycle')}",
         f"- Agent cost: ${s.get('agent_cost_usd')} over {len(s.get('agent_calls', []))} calls; "
         f"{len(s.get('render_attempts', []))} Fal.ai render attempts",
         f"- Email: {s['email']}; simulated replies: {s.get('replies_simulated')}", ""]
    if s.get("run_errors"):
        L += ["## Run error", "", f"```\n{json.dumps(s['run_errors'], indent=2, default=str)}\n```", ""]
    if s.get("variations"):
        L += ["## The three variations sent for evaluation", ""]
        for v in s["variations"]:
            L += [f"### {v['label']}: `{v['variant_id']}` (pre-score {v['pre_score']})",
                  f"- Approach: {v['approach']}", f"- Hook: {v['hook']}",
                  f"- Overlay: {v['overlay'].get('headline')} / {v['overlay'].get('stat_line')}",
                  f"- Caption: {v['caption']}", f"- Hashtags: {' '.join(v['hashtags'])}",
                  f"- Files: {', '.join(v['files'])}", ""]
    if s.get("decision"):
        L += ["## Decision (from the SIMULATED reply)", "", f"- {s['decision']['mode']}: {s['decision']['reason']}", ""]
        L += ["| Rank | Label | Variant | Score | Source |", "|---|---|---|---|---|"]
        L += [f"| {c['rank']} | {c['label']} | {c['variant_id']} | {c['weighted_score']} | {c['score_source']} |"
              for c in s.get("scorecards", [])]
        L.append("")
    if s.get("winner_files"):
        L += ["## Winner", "", f"- {s['library_record']['record_id']}: {s['library_record']['hook']}",
              f"- Files: {', '.join(s['winner_files'])}", ""]
    r = s.get("retries", {})
    L += ["## Retries and failures", "",
          f"- Agent re-prompts after validation errors: {len(r.get('agent_reprompts', []))}"]
    L += [f"  - {c['agent']}: {'; '.join(c.get('rejected_for', []))[:400]}" for c in r.get("agent_reprompts", [])]
    L += [f"- Agent call failures: {len(r.get('agent_failures', []))}"]
    L += [f"  - {c['agent']}: {c.get('error')}" for c in r.get("agent_failures", [])]
    L += [f"- Fal.ai render failures: {len(r.get('render_failures', []))}"]
    L += [f"  - {a['model']} {a['size']}: {a.get('error')}" for a in r.get("render_failures", [])]
    L += [f"- Follow-up emails: {r.get('follow_up_emails', 0)}"]
    qc = [v for v in s.get("variants_rendered", []) if not v["qc_passed"]]
    L += [f"- Variants failing QC: {len(qc)}"] + [f"  - {v['variant_id']}: {', '.join(v['failed_checks'])}" for v in qc]
    L += [f"- Warnings logged: {len(s.get('warnings', []))}"] + [f"  - {w[:300]}" for w in s.get("warnings", [])[:15]]
    L += ["", "## Agent calls", "", "| Agent | Task | OK | Re-prompt | Turns | Cost $ | Seconds |", "|---|---|---|---|---|---|---|"]
    L += [f"| {c['agent']} | {c['task'][:50]} | {c['ok']} | {c['retry_after_rejection']} | {c.get('turns')} | "
          f"{c.get('cost_usd')} | {c['seconds']} |" for c in s.get("agent_calls", [])]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
