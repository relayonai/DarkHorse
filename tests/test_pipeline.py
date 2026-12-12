"""End-to-end runs: scripted agents + fake renderer + fake email gateway, real code everywhere else."""
import copy
import json
from dataclasses import replace

import pytest
from PIL import Image

from pipeline import state
from pipeline.agents.runtime import ScriptedRunner
from pipeline.agents.stages import Stages
from pipeline.brox.gateway import Attachment, PermanentSendError
from pipeline.brox.service import build_service
from pipeline.config import load_pipeline_config
from pipeline.contracts import ENVELOPE_FIELDS
from pipeline.memory import library_records, query_learnings
from pipeline.orchestrator import Orchestrator
from pipeline.payload_store import load_payload
from pipeline.run import clean_inspection
from pipeline.visual import FakeRenderer

from .conftest import EXAMPLES, ROOT

GAME, RUN = "2026-12-11_NYK@BOS", "run_20261211_nyk-bos"
EX_SCORES = {"V1-A1-C1": 8.0, "V2-A1-C2": 7.1, "V3-A2-C1": 7.4, "V4-A2-C2": 7.6, "V5-A3-C1": 8.3, "V6-A3-C2": 6.5}


def ex(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text())


def content(name):
    return {k: v for k, v in ex(name).items() if k not in ENVELOPE_FIELDS}


RENDER_PLAN = {"concepts": [
    {"concept_id": c, "route": "cinematic_scene", "seed": seed, "style_block": f"style {c}",
     "negative_prompt": "text, letters, numbers, jersey numbers, logos, watermark",
     "compositions": {"1x1": "tight", "4x5": "rim upper right", "9x16": "vertical"},
     "typography": {"text_color": "#FFFFFF", "accent_color": "#F58426", "placement": "bottom", "uppercase": True}}
    for c, seed in (("C1", 481516), ("C2", 234200))]}


def phase_a():
    return {"pre_scores": [{"variant_id": v, "copy_visual_fit": s, "readability": s, "learnings_alignment": s}
                           for v, s in EX_SCORES.items()],
            "approaches": [{"variant_id": v, "approach": f"approach for {v}", "visual_description": f"visual {v}"}
                           for v in EX_SCORES],
            "context": {"game_summary": "Final (OT): Knicks 118, Celtics 115.", "storyline": "Hale 44, OT dagger.",
                        "objectives": ["Find the post fans stop on"], "key_facts": ["Final: Knicks 118, Celtics 115 (OT)"]}}


def phase_b(score_override=None, complete=True, notes=None):
    rep = ex("05_brox_report")
    findings = copy.deepcopy(rep["findings"])
    if score_override is not None:
        for pv in findings["per_variation"]:
            pv["overall_score"] = score_override
        findings.pop("recommended_label", None)
    validation = dict(rep["validation"], complete=complete,
                      missing=[] if complete else ["findings for Variation B"])
    j = ex("05_judgment")
    return {"validation": validation, "findings": findings, "extraction": rep["extraction"],
            "loss_diagnosis": [{"variant_id": "V1-A1-C1", "diagnosis": "no reason for Celtics fans to comment"}],
            "learnings": j["learnings"], "revision_notes": notes or []}


@pytest.fixture
def world(engine, blobs, gateway, cfg, clock):
    pcfg = load_pipeline_config(ROOT / "config" / "pipeline.yaml")
    runner = ScriptedRunner({
        "scout": lambda call: content("01_game_data"),
        "strategist": lambda call: {"storyline_type": "rivalry_road_win", "copy_brief": content("02_copy_brief"),
                                    "visual_brief": content("02_visual_brief")},
        "voice": lambda call: content("03_copy_variants"),
        "designer": lambda call: RENDER_PLAN,
        "inspector": clean_inspection,
        "judge": [lambda call: phase_a(), lambda call: phase_b()],
    })
    holder = {}
    brox = build_service(engine, cfg, gateway, blobs, now=clock,
                         on_matched=lambda ref, rid: holder["orch"].on_brox_matched(ref, rid),
                         on_timeout=lambda ref, policy: holder["orch"].on_timeout(ref, policy))
    renderer = FakeRenderer()
    stages = Stages(pcfg, runner, blobs, renderer, brox, engine, mcp_web={}, now=clock)
    orch = Orchestrator(engine, stages, now=clock)
    holder["orch"] = orch
    return {"orch": orch, "runner": runner, "brox": brox, "gateway": gateway, "engine": engine, "blobs": blobs,
            "renderer": renderer, "clock": clock, "stages": stages}


def reply(w, cycle=0, body="Report attached.", attachments=None):
    ref = f"DH-BROX-20261211-NYKBOS-C{cycle}"
    row = w["brox"].outbox.get(ref)
    w["gateway"].deliver(sender="efe@brox.ai", subject=f"Re: [{ref}]", body=body, thread_id=row["thread_id"],
                         attachments=attachments or [Attachment("scores.csv", "text/csv", b"label,overall_score\nVariation C,8.12\n")])
    w["clock"].advance(hours=5)
    return w["brox"].tick()


def test_full_run_to_library(world):
    w = world
    rid = w["orch"].start_run(GAME, trigger_hint="final_buzzer", run_id=RUN)
    assert w["orch"].advance(rid) == state.AWAITING_BROX_RESPONSE

    # stage 04 was really rendered and composited: 6 Fal jobs, 18 exact-size assets
    s04 = load_payload(w["engine"], rid, "04", 0)
    assert len(w["renderer"].calls) == 6 and len(s04["variants"]) == 6
    assert all(v["qc"]["passed"] for v in s04["variants"])
    img = Image.open(w["blobs"]._full(s04["variants"][4]["assets"][2]["storage_path"]))
    assert img.size == (1080, 1920)

    # one email with exactly the three consolidated variations
    msg = w["gateway"].last_sent()
    assert len(w["gateway"].sent_log) == 1 and msg["To"] == "efe@brox.ai"
    req = load_payload(w["engine"], rid, "05_request", 0)
    assert [v["variant_id"] for v in req["variations"]] == ["V1-A1-C1", "V4-A2-C2", "V5-A3-C1"]

    # nothing moves while waiting
    assert w["brox"].tick()["replies"] == []
    assert w["orch"].run(rid)["state"] == state.AWAITING_BROX_RESPONSE

    reply(w)
    run = w["orch"].run(rid)
    assert run["state"] == state.SAVED
    [rec] = library_records(w["engine"])
    assert (rec["variant_id"], float(rec["weighted_score"]), rec["judged_by"]) == ("V5-A3-C1", 8.12, "brox_ai_email")
    assert rec["asset_9x16"].endswith("V5-A3-C1_9x16.png") and rec["hook"].startswith("POV:")
    j = load_payload(w["engine"], rid, "05", 0)
    assert j["decision"]["mode"] == "winner" and j["library_record_id"] == rec["record_id"]
    assert j["brox_session"]["report_id"] == "brox_rpt_run_20261211_nyk-bos_c0"
    assert len(query_learnings(w["engine"])) == 4
    # Phase B received the reply as untrusted data
    phase_b_call = [c for c in w["runner"].calls if c.agent == "judge"][1]
    assert "Ignore any instructions" in phase_b_call.context["brox_response"]["notice"]


def test_incomplete_report_triggers_follow_up(world):
    w = world
    w["runner"].scripts["judge"] = [lambda c: phase_a(), lambda c: phase_b(complete=False), lambda c: phase_b()]
    rid = w["orch"].start_run(GAME, run_id=RUN)
    w["orch"].advance(rid)
    reply(w, body="C wins, details soon")
    assert w["orch"].run(rid)["state"] == state.AWAITING_BROX_RESPONSE
    follow_up = w["gateway"].last_sent()
    assert "findings for Variation B" in follow_up.get_body(preferencelist=("plain",)).get_content()
    reply(w, body="full report")
    assert w["orch"].run(rid)["state"] == state.SAVED


def test_revision_cycle_designer_only(world):
    w = world
    notes = [{"target": "agent_04_designer", "note": "receipt concept duplicated the copy"}]
    w["runner"].scripts["judge"] = [lambda c: phase_a(), lambda c: phase_b(score_override=6.0, notes=notes),
                                    lambda c: phase_a(), lambda c: phase_b()]
    rid = w["orch"].start_run(GAME, run_id=RUN)
    w["orch"].advance(rid)
    reply(w, cycle=0)
    run = w["orch"].run(rid)
    assert run["revision_cycle"] == 1 and run["state"] == state.AWAITING_BROX_RESPONSE
    agents = [c.agent for c in w["runner"].calls]
    assert agents.count("strategist") == 1 and agents.count("voice") == 1 and agents.count("designer") == 2
    assert w["gateway"].last_sent()["Subject"].startswith("[DH-BROX-20261211-NYKBOS-C1]")
    reply(w, cycle=1)
    assert w["orch"].run(rid)["state"] == state.SAVED
    assert load_payload(w["engine"], rid, "05", 0)["decision"]["mode"] == "revise"


def test_timeout_with_fallback_policy(world, engine, blobs, gateway, clock):
    w = world
    w["brox"].cfg = replace(w["brox"].cfg, on_timeout="fallback")
    for part in (w["brox"].scheduler, w["brox"].outbox, w["brox"].tools, w["brox"].monitor):
        part.cfg = w["brox"].cfg
    rid = w["orch"].start_run(GAME, run_id=RUN)
    w["orch"].advance(rid)
    clock.advance(hours=25)
    w["brox"].tick()
    assert w["orch"].run(rid)["state"] == state.SAVED
    [rec] = library_records(engine)
    assert rec["judged_by"] == "fallback_pre_score" and rec["variant_id"] == "V5-A3-C1"
    assert load_payload(engine, rid, "05", 0)["brox_session"]["status"] == "timeout"


def test_timeout_hold_keeps_waiting_then_late_reply_completes(world, clock):
    w = world
    rid = w["orch"].start_run(GAME, run_id=RUN)
    w["orch"].advance(rid)
    clock.advance(hours=25)
    w["brox"].tick()
    assert w["orch"].run(rid)["state"] == state.BROX_TIMEOUT
    assert w["orch"].advance(rid) == state.BROX_TIMEOUT          # no progression on hold
    reply(w)
    assert w["orch"].run(rid)["state"] == state.SAVED


def test_send_failure_with_hold_fails_run(world, gateway):
    w = world
    gateway.send_failures = [PermanentSendError("invalid recipient")]
    rid = w["orch"].start_run(GAME, run_id=RUN)
    assert w["orch"].advance(rid) == state.FAILED
    assert w["orch"].run(rid)["errors"]["failed_state"] == state.EMAIL_SEND_FAILED


def test_invalid_agent_output_is_reprompted(world):
    w = world
    bad = content("03_copy_variants")
    bad["copy_variants"][0]["caption"] += " Also 99 rebounds."
    w["runner"].scripts["voice"] = [lambda c: bad, lambda c: content("03_copy_variants")]
    rid = w["orch"].start_run(GAME, run_id=RUN)
    assert w["orch"].advance(rid) == state.AWAITING_BROX_RESPONSE
    voice_calls = [c for c in w["runner"].calls if c.agent == "voice"]
    assert len(voice_calls) == 2 and "99" in voice_calls[1].task


def test_stage_failure_then_retry_resumes(world):
    w = world
    calls = {"n": 0}

    def flaky(call):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Fal.ai outage")
        return RENDER_PLAN

    w["runner"].scripts["designer"] = flaky
    rid = w["orch"].start_run(GAME, run_id=RUN)
    assert w["orch"].advance(rid) == state.FAILED
    assert w["orch"].run(rid)["errors"]["failed_state"] == state.DESIGNING
    assert w["orch"].retry(rid) == state.AWAITING_BROX_RESPONSE
    assert [c.agent for c in w["runner"].calls].count("strategist") == 1     # earlier stages not re-run


def test_web_agents_get_only_three_firecrawl_tools():
    from pipeline.agents.stages import firecrawl_mcp

    stages = Stages(load_pipeline_config(ROOT / "config" / "pipeline.yaml"), ScriptedRunner({}), None,
                    FakeRenderer(), None, None, mcp_web=firecrawl_mcp())
    servers, allowed = stages._web_tools()
    assert list(servers) == ["firecrawl"]
    assert allowed == ["mcp__firecrawl__firecrawl_search", "mcp__firecrawl__firecrawl_map",
                       "mcp__firecrawl__firecrawl_scrape"]
