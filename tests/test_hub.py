"""Agents played by Claude sessions (HubRunner): the run parks at every agent step and resumes on the answer."""
import json

from pipeline import state
from pipeline.agents.runtime import HubRunner
from pipeline.agents.stages import Stages
from pipeline.brox.fake_gateway import FileFakeGateway
from pipeline.brox.gateway import Attachment
from pipeline.brox.service import build_service
from pipeline.config import load_pipeline_config
from pipeline.orchestrator import WAITING_FOR_AGENT, Orchestrator
from pipeline.visual import FakeRenderer

from .conftest import ROOT
from .test_pipeline import GAME, RENDER_PLAN, content, phase_a, phase_b

ANSWERS = {
    "scout": lambda: content("01_game_data"),
    "strategist": lambda: {"storyline_type": "rivalry_road_win", "copy_brief": content("02_copy_brief"),
                           "visual_brief": content("02_visual_brief")},
    "voice": lambda: content("03_copy_variants"),
    "designer": lambda: RENDER_PLAN,
    "inspector": lambda: {"images": [
        {"image_id": f"{c}_{f}", "has_lettering": False, "has_realistic_face": False, "has_defects": False,
         "matches_brief": True, "note": "", "focal_boxes": []} for c in ("C1", "C2") for f in ("1x1", "4x5", "9x16")]},
}


def build(engine, blobs, cfg, clock, hub, mailbox):
    gw = FileFakeGateway(mailbox)
    holder = {}
    brox = build_service(engine, cfg, gw, blobs, now=clock,
                         on_matched=lambda ref, rid: holder["o"].on_brox_matched(ref, rid))
    stages = Stages(load_pipeline_config(ROOT / "config" / "pipeline.yaml"), HubRunner(hub), blobs, FakeRenderer(),
                    brox, engine, mcp_web={}, now=clock)
    holder["o"] = Orchestrator(engine, stages, now=clock)
    return holder["o"], brox, gw


def answer(orch, hub, judge_phase):
    call = json.loads(orch.pending.path.read_text())
    assert call["output_schema"] and call["role_file"].startswith("agents/") and "CONTEXT" in call["prompt"]
    data = ANSWERS[call["agent"]]() if call["agent"] != "judge" else (phase_a() if judge_phase == "A" else phase_b())
    (hub / call["answer_path"]).parent.mkdir(parents=True, exist_ok=True)
    (hub / call["answer_path"]).write_text(json.dumps(data))
    return call["agent"]


def test_hub_run_parks_and_resumes_to_library(engine, blobs, cfg, clock, tmp_path):
    hub, mailbox = tmp_path / "hub", tmp_path / "mailbox.json"
    orch, brox, gw = build(engine, blobs, cfg, clock, hub, mailbox)
    rid = orch.start_run(GAME, "final_buzzer")
    played = []
    while (result := orch.advance(rid)) == WAITING_FOR_AGENT:
        assert orch.run(rid)["state"] not in (state.FAILED,)        # parked, not failed
        played.append(answer(orch, hub, "A"))
        orch, brox, gw = build(engine, blobs, cfg, clock, hub, mailbox)  # a fresh process on resume
    assert played == ["scout", "strategist", "voice", "designer", "inspector", "judge"]
    assert result == state.AWAITING_BROX_RESPONSE

    row = brox.outbox.get("DH-BROX-20261211-NYKBOS-C0")
    orch, brox, gw = build(engine, blobs, cfg, clock, hub, mailbox)    # mailbox survives between processes
    gw.deliver(sender=cfg.allowed_reply_senders[0], subject="Re: [DH-BROX-20261211-NYKBOS-C0]",
               thread_id=row["thread_id"], body="Report attached.",
               attachments=[Attachment("scores.csv", "text/csv", b"label,overall_score\nVariation C,8.12\n")])
    brox.tick()
    assert orch.pending is not None and orch.pending.agent == "judge"
    assert orch.run(rid)["state"] == state.RESPONSE_RECEIVED
    answer(orch, hub, "B")
    orch, brox, gw = build(engine, blobs, cfg, clock, hub, mailbox)
    assert orch.advance(rid) == state.SAVED


def test_hub_call_ids_are_stable_and_reprompts_are_new_calls(tmp_path):
    from dataclasses import replace

    from pipeline.agents.runtime import AgentCall

    c = AgentCall("voice", "write", {"a": 1}, {"type": "object"})
    assert HubRunner.call_id(c) == HubRunner.call_id(AgentCall("voice", "write", {"a": 1}, {"type": "object"}))
    assert HubRunner.call_id(c) != HubRunner.call_id(replace(c, task="write\n\nYour previous output was rejected."))
