"""The vision check on backgrounds: what gets rejected, re-rendered, replaced, and where text may go."""
import asyncio
import base64
import copy
import json

import pytest
from PIL import Image

from pipeline import checks, state, visual
from pipeline.agents.runtime import AgentCall, ClaudeAgentRunner, HubRunner, PendingAgentCall, prompt_messages
from pipeline.config import AgentSettings, load_pipeline_config
from pipeline.payload_store import load_payload
from pipeline.visual import FakeRenderer, choose_placement, compose_overlay, compose_variants, render_backgrounds

from .conftest import ROOT, png_bytes
from .test_pipeline import GAME, RUN, content, world  # noqa: F401 - fixture
from .test_rendering import PLAN

OVERLAYS = [{"headline": "CUP SZN. CELTICS RUN INDY.", "stat_line": "BOS 94 · SAS 84 | NBA Cup Champions"}]


@pytest.fixture
def pcfg():
    return load_pipeline_config(ROOT / "config" / "pipeline.yaml")


def verdict(image_id, **kw):
    return {"image_id": image_id, "has_lettering": False, "has_realistic_face": False, "has_defects": False,
            "matches_brief": True, "note": "", "focal_boxes": [], **kw}


def inspector(*bad_rounds):
    """Inspector whose nth round flags the given image ids; later rounds are clean."""
    rounds, seen = list(bad_rounds), []

    def inspect(items):
        seen.append([i["image_id"] for i in items])
        bad = rounds.pop(0) if rounds else {}
        return {i["image_id"]: verdict(i["image_id"], **bad.get(i["image_id"], {})) for i in items}
    inspect.seen = seen
    return inspect


def test_background_with_lettering_is_rendered_again_with_a_new_seed(pcfg, blobs):
    r = FakeRenderer()
    inspect = inspector({"C1_4x5": {"has_lettering": True, "note": "jersey shows 30"}})
    out = render_backgrounds(PLAN, pcfg, r, blobs, "runs/r/c0", inspect=inspect)
    assert inspect.seen == [["C1_1x1", "C1_4x5", "C1_9x16"], ["C1_4x5"]]     # only the bad one again
    seeds = [c["seed"] for c in r.calls if c["size"] == (1088, 1360)]
    assert len(seeds) == 2 and seeds[0] != seeds[1]
    by = {b["format"]: b for b in out}
    assert by["4x5"]["rerenders"] == 1 and by["4x5"]["problems"] == [] and by["1x1"]["rerenders"] == 0


@pytest.mark.parametrize("flag", [{"has_lettering": True}, {"has_realistic_face": True}, {"has_defects": True},
                                  {"matches_brief": False}])
def test_every_kind_of_problem_rejects_the_image(pcfg, blobs, flag):
    inspect = inspector({"C1_1x1": flag})
    render_backgrounds(PLAN, pcfg, FakeRenderer(), blobs, "runs/r/c0", inspect=inspect)
    assert inspect.seen[1] == ["C1_1x1"]


def test_background_that_stays_bad_is_replaced_by_a_subject_free_one(pcfg, blobs):
    r = FakeRenderer()
    bad = {"C1_1x1": {"has_lettering": True}}
    out = render_backgrounds(PLAN, pcfg, r, blobs, "runs/r/c0", palette={"primary": "#007A33", "secondary": "#BA9653"},
                             inspect=inspector(*[bad] * (pcfg.max_vision_rerenders + 1)))
    b = next(b for b in out if b["format"] == "1x1")
    assert b["safe_fallback"] is True and b["problems"] == []
    assert "dark arena" not in b["prompt"] and "green" in b["prompt"] and "#" not in b["prompt"]


def test_variant_fails_qc_when_even_the_replacement_is_bad(pcfg, blobs):
    bad = {"C1_1x1": {"has_lettering": True, "note": "fake signature"}}
    out = render_backgrounds(PLAN, pcfg, FakeRenderer(), blobs, "runs/r/c0", inspect=inspector(*[bad] * 9))
    [v] = compose_variants(PLAN, [{"copy_id": "A1", "overlay": OVERLAYS[0]}], out, pcfg, blobs, "runs/r/c0")
    assert v["qc"]["checks"]["background_clean"] is False and v["qc"]["passed"] is False


# --- where the text goes ---------------------------------------------------------------------------

TYPO = {"text_color": "#FFFFFF", "accent_color": "#BA9653", "placement": "top"}


def test_text_moves_away_from_the_subject(pcfg):
    head_at_top = [{"what": "head", "box": [40, 12, 60, 30]}]
    trophy_at_bottom = [{"what": "trophy", "box": [40, 70, 60, 90]}]
    assert choose_placement(OVERLAYS, "4x5", TYPO, [], pcfg) == "top"
    assert choose_placement(OVERLAYS, "4x5", TYPO, head_at_top, pcfg) == "bottom"
    assert choose_placement(OVERLAYS, "4x5", TYPO, head_at_top + trophy_at_bottom, pcfg) is None


def test_background_with_no_room_for_text_is_rendered_again(pcfg, blobs):
    boxes = [{"what": "head", "box": [40, 8, 60, 30]}, {"what": "trophy", "box": [40, 70, 60, 95]}]
    inspect = inspector({"C1_1x1": {"focal_boxes": boxes}})
    render_backgrounds(PLAN, pcfg, FakeRenderer(), blobs, "runs/r/c0", inspect=inspect, overlays={"C1": OVERLAYS})
    assert inspect.seen[1] == ["C1_1x1"]


def test_variant_text_is_drawn_where_the_background_has_room(pcfg, blobs):
    inspect = inspector({f"C1_{f}": {"focal_boxes": [{"what": "trophy", "box": [40, 70, 60, 85]}]} for f in pcfg.formats})
    out = render_backgrounds(PLAN, pcfg, FakeRenderer(), blobs, "runs/r/c0", inspect=inspect, overlays={"C1": OVERLAYS})
    assert PLAN["concepts"][0]["typography"]["placement"] == "bottom" and {b["placement"] for b in out} == {"top"}


@pytest.mark.parametrize("fmt", ["1x1", "4x5", "9x16"])
def test_text_block_stays_compact(pcfg, fmt):
    w, h = pcfg.formats[fmt]
    comp = compose_overlay(Image.new("RGB", (w, h)), OVERLAYS[0]["headline"], OVERLAYS[0]["stat_line"], fmt, TYPO, pcfg)
    assert comp.text_bbox[3] - comp.text_bbox[1] <= pcfg.max_text_height * h


# --- pairing images with copy ------------------------------------------------------------------------

def test_copy_is_only_paired_with_concepts_made_for_it(world):  # noqa: F811
    vb = content("02_visual_brief")
    vb["concepts"][0]["angle_ids"], vb["concepts"][1]["angle_ids"] = ["A1"], ["A2", "A3"]
    world["runner"].scripts["strategist"] = lambda c: {"storyline_type": "x", "copy_brief": content("02_copy_brief"),
                                                       "visual_brief": vb}
    pre = {"copy_visual_fit": 8, "readability": 8, "learnings_alignment": 8}
    ids = ["V1-A1-C1", "V2-A2-C2", "V3-A3-C2"]
    from .test_pipeline import phase_a
    world["runner"].scripts["judge"] = [lambda c: dict(phase_a(), pre_scores=[{"variant_id": i, **pre} for i in ids])]
    rid = world["orch"].start_run(GAME, run_id=RUN)
    assert world["orch"].advance(rid) == state.AWAITING_BROX_RESPONSE
    assert [v["variant_id"] for v in load_payload(world["engine"], rid, "04", 0)["variants"]] == ids


def test_visual_brief_must_cover_every_angle():
    vb = content("02_visual_brief")
    vb["concepts"][0]["angle_ids"], vb["concepts"][1]["angle_ids"] = ["A1"], ["A9"]
    errs = " ".join(checks.visual_brief(vb, ["A1", "A2", "A3"]))
    assert "A9" in errs and "A2" in errs and "A3" in errs


def test_render_prompts_may_not_mention_lettering():
    plan = copy.deepcopy(PLAN)
    plan["concepts"][0]["style_block"] = "player in a plain uniform with no number"
    plan["concepts"][0]["compositions"]["4x5"] = "top 25% kept for the headline"
    errs = " ".join(checks.render_plan(plan, {"concepts": [{"concept_id": "C1"}]}))
    assert "number" in errs and "headline" in errs


# --- the inspector agent ------------------------------------------------------------------------------

def test_inspector_must_answer_for_every_image(world):  # noqa: F811
    answers = []

    def forgetful(call):
        ids = [name for name, _ in call.images]
        answers.append(ids)
        return {"images": [verdict(i) for i in (ids[:-1] if len(answers) == 1 else ids)]}
    world["runner"].scripts["inspector"] = forgetful
    rid = world["orch"].start_run(GAME, run_id=RUN)
    assert world["orch"].advance(rid) == state.AWAITING_BROX_RESPONSE
    assert len(answers) == 2 and len(answers[0]) == 6


def test_images_reach_claude_as_image_blocks():
    call = AgentCall("inspector", "check", {}, {"type": "object"}, images=[("C1_1x1", b"jpegdata")])

    async def collect():
        return [m async for m in prompt_messages(call)]
    [msg] = asyncio.run(collect())
    blocks = msg["message"]["content"]
    assert [b["type"] for b in blocks] == ["text", "text", "image"] and "C1_1x1" in blocks[1]["text"]
    assert base64.b64decode(blocks[2]["source"]["data"]) == b"jpegdata"
    assert ClaudeAgentRunner(AgentSettings(), runtime_dir="/nonexistent").agents_dir.joinpath("04b-inspector.md").exists()


def test_hub_call_hands_over_the_images(tmp_path):
    call = AgentCall("inspector", "check", {}, {"type": "object"}, images=[("C1_1x1", png_bytes())])
    with pytest.raises(PendingAgentCall) as exc:
        HubRunner(tmp_path).run(call)
    body = json.loads(exc.value.path.read_text())
    assert (tmp_path / body["images"][0]).read_bytes() == png_bytes()


def test_resumed_design_stage_keeps_its_plan_and_images(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(visual, "_pause", lambda s: None)
    w, calls = world, {"n": 0}

    def flaky(call):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("API outage")
        return {"images": [verdict(i) for i, _ in call.images]}
    w["runner"].scripts["inspector"] = flaky
    rid = w["orch"].start_run(GAME, run_id=RUN)
    assert w["orch"].advance(rid) == state.FAILED
    assert w["orch"].retry(rid) == state.AWAITING_BROX_RESPONSE
    assert [c.agent for c in w["runner"].calls].count("designer") == 1 and len(w["renderer"].calls) == 6
