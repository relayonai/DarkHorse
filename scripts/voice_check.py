"""Live check of Agent 03 (The Voice) with its current prompt, caption bank included.

Runs only the Voice agent on a copy brief (the worked example by default), with the same validation as the pipeline
(schema + fact_lock), then reports whether it reused hooks or calls to action from the caption bank. Nothing else runs:
no Firecrawl, no Fal.ai, no email. Needs ANTHROPIC_API_KEY (or .env).

    env -u ANTHROPIC_BASE_URL python scripts/voice_check.py [--brief examples/02_copy_brief.json] [--out var/voice-check]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import checks  # noqa: E402
from pipeline.agents.runtime import AgentCall, ClaudeAgentRunner, StageOutputError, run_validated  # noqa: E402
from pipeline.config import load_env_file, load_pipeline_config  # noqa: E402
from pipeline.contracts import content_schema, errors_for  # noqa: E402

BANK = ROOT / "agents" / "03-voice-caption-bank.json"


def bank_reuse(copy: dict, bank: list[dict]) -> list[str]:
    hooks = {ex["hook"].strip().lower(): ex["id"] for ex in bank}
    ctas = {ex["caption"].split("\n\n")[-1].strip().lower(): ex["id"] for ex in bank}
    found = []
    for v in copy["copy_variants"]:
        if v["hook"].strip().lower() in hooks:
            found.append(f"{v['copy_id']}: hook copied from bank #{hooks[v['hook'].strip().lower()]}")
        last = v["caption"].split("\n\n")[-1].strip().lower()
        if last in ctas:
            found.append(f"{v['copy_id']}: call to action copied from bank #{ctas[last]}")
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--brief", default=str(ROOT / "examples" / "02_copy_brief.json"))
    ap.add_argument("--out", default=str(ROOT / "var" / "voice-check"))
    args = ap.parse_args()
    load_env_file(ROOT / ".env")
    cfg = load_pipeline_config(ROOT / "config" / "pipeline.yaml")
    brief = json.loads(Path(args.brief).read_text())
    env = {"schema_version": "1.0", "run_id": brief["run_id"], "game_id": brief["game_id"],
           "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
           "status": "ok", "producer": "agent_03_voice", "revision_cycle": 0,
           "variant_ids": [a["angle_id"] for a in brief["angles"]]}

    def validate(data: dict) -> list[str]:
        full = {**env, **data}
        return errors_for("03_copy_variants", full) or checks.copy_variants(full, brief)

    call = AgentCall("voice", "Write one copy variant per angle (run stage 03, revision cycle 0).",
                     {"copy_brief": brief, "learnings": []}, content_schema("03_copy_variants"))
    runner = ClaudeAgentRunner(cfg.agents, runtime_dir=ROOT / "var" / "runtime")
    try:
        result = run_validated(runner, call, validate, cfg.agents.output_retries)
    except StageOutputError as exc:
        print(f"FAILED validation after retries: {exc}")
        return 1
    copy = {**env, **result.data}
    reuse = bank_reuse(copy, json.loads(BANK.read_text())["examples"])
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "03_copy_variants.json").write_text(json.dumps(copy, ensure_ascii=False, indent=2))
    for v in copy["copy_variants"]:
        print(f"\n[{v['copy_id']}] self-score {v.get('self_score')}\n{v['caption']}\n"
              f"{' '.join(v['hashtags'])}\nOverlay: {v['overlay']['headline']} | {v['overlay'].get('stat_line', '')}")
    print(f"\nvalidation: passed · cost ${result.cost_usd} · turns {result.turns}")
    print("bank reuse: " + ("; ".join(reuse) if reuse else "none"))
    print(f"saved to {out / '03_copy_variants.json'}")
    return 1 if reuse else 0


if __name__ == "__main__":
    sys.exit(main())
