"""Command line for the pipeline.

    python -m pipeline.run demo [--out var/demo]                 # offline end-to-end run, no credentials
    python -m pipeline.run start --game-id 2026-12-11_NYK@BOS --hint final_buzzer [--url URL ...]
    python -m pipeline.run status  --run-id RUN_ID
    python -m pipeline.run advance --run-id RUN_ID
    python -m pipeline.run retry   --run-id RUN_ID
    python -m pipeline.run worker  [--interval 60]               # Brox AI email loop; resumes runs on replies
    python -m pipeline.run library [--status ready]

Live mode needs ANTHROPIC_API_KEY (Claude Agent SDK), FIRECRAWL_API_KEY (+ Node.js for the Firecrawl MCP
server), FAL_KEY, and the Brox AI email settings described in pipeline/brox/service.py.
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

from .agents.runtime import ClaudeAgentRunner
from .agents.stages import Stages
from .brox.service import build_from_env
from .config import load_env_file, load_pipeline_config
from .memory import library_records
from .orchestrator import Orchestrator
from .visual import FalRenderer

ROOT = Path(__file__).resolve().parent.parent


def make_runner(pcfg):
    """Claude (Agent SDK) or an open-source model on any OpenAI-compatible server (e.g. vLLM on Modal)."""
    import os

    if pcfg.agents.provider == "open_model":
        from .agents.openai_runner import OpenAICompatRunner
        from .agents.web_tools import FirecrawlWebTools

        om = pcfg.open_model
        base = os.environ.get("LLM_BASE_URL")
        if not base:
            raise SystemExit("agents.provider is open_model: set LLM_BASE_URL (e.g. https://<workspace>--darkhorse-llm-serve.modal.run/v1)")
        return OpenAICompatRunner(base, os.environ.get("LLM_API_KEY", ""), om.model, web=FirecrawlWebTools(),
                                  max_tool_rounds=om.max_tool_rounds, temperature=om.temperature,
                                  max_tokens=om.max_tokens, extra_body=om.extra_body)
    return ClaudeAgentRunner(pcfg.agents)


def build_live() -> tuple[Orchestrator, object]:
    pcfg = load_pipeline_config(ROOT / "config" / "pipeline.yaml")
    holder: dict = {}
    brox = build_from_env(on_matched=lambda ref, rid: holder["o"].on_brox_matched(ref, rid),
                          on_timeout=lambda ref, policy: holder["o"].on_timeout(ref, policy))
    stages = Stages(pcfg, make_runner(pcfg), brox.blobs, FalRenderer(pcfg.fal_timeout_seconds), brox, brox.engine)
    holder["o"] = Orchestrator(brox.engine, stages)
    return holder["o"], brox


def clean_inspection(call) -> dict:
    """Scripted Agent 04b: every image is fine."""
    return {"images": [{"image_id": name, "has_lettering": False, "has_realistic_face": False, "has_defects": False,
                        "matches_brief": True, "note": "", "focal_boxes": []} for name, _ in call.images]}


def demo_runner():
    """Scripted agents that replay the worked example (examples/*.json)."""
    from .agents.runtime import ScriptedRunner
    from .contracts import ENVELOPE_FIELDS

    ex = lambda n: json.loads((ROOT / "examples" / f"{n}.json").read_text())  # noqa: E731
    content = lambda n: {k: v for k, v in ex(n).items() if k not in ENVELOPE_FIELDS}  # noqa: E731
    scores = {"V1-A1-C1": 8.0, "V2-A1-C2": 7.1, "V3-A2-C1": 7.4, "V4-A2-C2": 7.6, "V5-A3-C1": 8.3, "V6-A3-C2": 6.5}
    plan = {"concepts": [{"concept_id": c, "route": "cinematic_scene", "seed": s, "style_block": "cinematic",
                          "negative_prompt": "text, letters, numbers, logos, watermark",
                          "compositions": {"1x1": "tight", "4x5": "rim upper right", "9x16": "vertical"},
                          "typography": {"text_color": "#FFFFFF", "accent_color": "#F58426", "placement": "bottom"}}
                         for c, s in (("C1", 481516), ("C2", 234200))]}
    rep, judg = ex("05_brox_report"), ex("05_judgment")
    return ScriptedRunner({
        "scout": lambda c: content("01_game_data"),
        "strategist": lambda c: {"storyline_type": "rivalry_road_win", "copy_brief": content("02_copy_brief"),
                                 "visual_brief": content("02_visual_brief")},
        "voice": lambda c: content("03_copy_variants"),
        "designer": lambda c: plan,
        "inspector": clean_inspection,
        "judge": [lambda c: {"pre_scores": [{"variant_id": v, "copy_visual_fit": s, "readability": s,
                                             "learnings_alignment": s} for v, s in scores.items()],
                             "approaches": [{"variant_id": v, "approach": f"approach {v}", "visual_description": v}
                                            for v in scores],
                             "context": {"game_summary": "Final (OT): Knicks 118, Celtics 115.",
                                         "storyline": "Hale 44, career high, OT dagger.",
                                         "objectives": ["Find the post NBA fans stop on, share and comment on"],
                                         "key_facts": ["Final: Knicks 118, Celtics 115 (OT)"]}},
                  lambda c: {"validation": rep["validation"], "findings": rep["findings"],
                             "extraction": rep["extraction"], "learnings": judg["learnings"],
                             "loss_diagnosis": [{"variant_id": "V1-A1-C1", "diagnosis": "no hook for Celtics fans"}]}],
    })


def demo(out: Path) -> int:
    """Run the worked example end to end with scripted agents, a fake renderer and a fake mailbox."""
    import tempfile

    from .brox.fake_gateway import FakeGateway
    from .brox.gateway import Attachment
    from .brox.service import build_service
    from .config import BroxEmailConfig
    from .db import create_all, make_engine
    from .storage import LocalBlobStore
    from .visual import FakeRenderer

    runner = demo_runner()
    work = Path(tempfile.mkdtemp(prefix="dh-demo-"))
    engine = make_engine(f"sqlite:///{work / 'demo.db'}")
    create_all(engine)
    blobs, gw = LocalBlobStore(work / "blobs"), FakeGateway()
    cfg = BroxEmailConfig(sender="ops@darkhorse.example", to="efe@brox.ai", allowed_reply_senders=("efe@brox.ai",),
                          allowed_reply_domains=("brox.ai",), malware_scan=False)
    holder: dict = {}
    brox = build_service(engine, cfg, gw, blobs, on_matched=lambda r, i: holder["o"].on_brox_matched(r, i))
    pcfg = load_pipeline_config(ROOT / "config" / "pipeline.yaml")
    orch = Orchestrator(engine, Stages(pcfg, runner, blobs, FakeRenderer(), brox, engine, mcp_web={}))
    holder["o"] = orch

    rid = orch.start_run("2026-12-11_NYK@BOS", trigger_hint="final_buzzer", run_id="run_20261211_nyk-bos")
    print("1. stages 01-05A        ->", orch.advance(rid))
    print("   email to Brox AI     ->", gw.last_sent()["Subject"])
    row = brox.outbox.get("DH-BROX-20261211-NYKBOS-C0")
    gw.deliver(sender="Efe <efe@brox.ai>", subject=f"Re: {gw.last_sent()['Subject']}", thread_id=row["thread_id"],
               body="Report attached. Variation C wins.",
               attachments=[Attachment("scores.csv", "text/csv", b"label,overall_score\nVariation C,8.12\n")])
    brox.tick()
    print("2. after Brox AI reply  ->", orch.run(rid)["state"])
    [rec] = library_records(engine)
    print(f"3. library record       -> {rec['record_id']}  score {float(rec['weighted_score'])}  ({rec['judged_by']})")
    print(f"   hook                 -> {rec['hook']}")
    out.mkdir(parents=True, exist_ok=True)
    for fmt in ("1x1", "4x5", "9x16"):
        shutil.copy(blobs._full(rec[f"asset_{fmt}"]), out / f"winner_{fmt}.png")
    print(f"   winning assets       -> {out}/winner_{{1x1,4x5,9x16}}.png  (gradient stand-ins for Fal.ai renders)")
    return 0 if orch.run(rid)["state"] == "SAVED" else 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m pipeline.run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo")
    d.add_argument("--out", default="var/demo")
    s = sub.add_parser("start")
    s.add_argument("--game-id", required=True)
    s.add_argument("--hint")
    s.add_argument("--url", action="append", default=[])
    for name in ("status", "advance", "retry"):
        sub.add_parser(name).add_argument("--run-id", required=True)
    w = sub.add_parser("worker")
    w.add_argument("--interval", type=int, default=60)
    lib = sub.add_parser("library")
    lib.add_argument("--status")
    args = ap.parse_args()
    load_env_file(ROOT / ".env")
    logging.basicConfig(level=logging.INFO if args.cmd in ("worker", "start", "advance", "retry") else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.cmd == "demo":
        sys.exit(demo(Path(args.out)))
    orch, brox = build_live()
    if args.cmd == "start":
        rid = orch.start_run(args.game_id, args.hint, args.url)
        print(rid, orch.advance(rid))
    elif args.cmd == "status":
        r = orch.run(args.run_id)
        print(json.dumps({k: r[k] for k in ("run_id", "game_id", "state", "revision_cycle", "errors")}, default=str, indent=2))
    elif args.cmd == "advance":
        print(orch.advance(args.run_id))
    elif args.cmd == "retry":
        print(orch.retry(args.run_id))
    elif args.cmd == "worker":
        brox.run_forever(args.interval)
    elif args.cmd == "library":
        for rec in library_records(brox.engine, args.status):
            print(rec["record_id"], rec["status"], rec["weighted_score"], rec["hook"])


if __name__ == "__main__":
    main()
