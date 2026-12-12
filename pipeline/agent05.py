"""Agent 05's deterministic logic: consolidation into 3 variations, the request payload, the decision.

The LLM supplies judgment (pre-scores, wording, report extraction, diagnosis, learnings). Everything
that must be exact or auditable (selection rules, preservation checks, scoring order, thresholds,
revision limits) is plain code here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

LABELS = ("Variation A", "Variation B", "Variation C")
METRIC_WEIGHTS = {"stop_scroll": 0.30, "share_intent": 0.25, "comment_intent": 0.20, "save_intent": 0.15, "clarity": 0.10}
BORDA = {1: 10.0, 2: 6.7, 3: 3.3}
DELIVERABLES = [
    "Ranking of Variations A, B and C, and the recommended winner",
    "Score 0-10 per variation for: stop scrolling, share intent, comment intent, save intent, clarity (overall score if available)",
    "Results by fan segment where available",
    "Key findings per variation: strengths, weaknesses, representative fan verbatims",
    "Overall conclusions and recommendations for future posts",
    "Optional: the attached scores template (CSV) filled in",
    "Reply in this email thread and keep the reference ID in the subject",
]


class ConsolidationError(ValueError):
    pass


def pre_score(entry: dict[str, float]) -> float:
    return round(0.4 * entry["copy_visual_fit"] + 0.3 * entry["readability"] + 0.3 * entry["learnings_alignment"], 2)


def fan_segment(team_name: str) -> str:
    return team_name.split()[-1].lower() + "_fans"


def requested_panel(game: dict[str, Any]) -> list[dict[str, Any]]:
    home, away = game["home"], game["away"]
    winner, loser = (home, away) if home["score"] > away["score"] else (away, home)
    return [{"segment": fan_segment(winner["name"]), "weight": 0.25},
            {"segment": fan_segment(loser["name"]), "weight": 0.20},
            {"segment": "casual_fans", "weight": 0.20},
            {"segment": "stats_fantasy", "weight": 0.15},
            {"segment": "meme_culture", "weight": 0.20}]


@dataclass
class Consolidation:
    picks: list[dict[str, Any]]           # stage-04 variants, in label order
    scores: dict[str, float]
    rationale: str
    excluded: list[str]


def consolidate(copy_brief: dict, stage04: dict, plan: dict) -> Consolidation:
    """One variation per angle, best pre-score pairing, both concepts represented when possible."""
    scores = {e["variant_id"]: pre_score(e) for e in plan["pre_scores"]}
    variants = {v["variant_id"]: v for v in stage04["variants"]}
    missing = set(variants) - set(scores)
    if missing:
        raise ConsolidationError(f"pre_scores missing for {sorted(missing)}")
    eligible = [v for v in stage04["variants"] if v["qc"]["passed"]]
    notes = []
    picks: list[dict] = []
    for angle in copy_brief["angles"]:
        cands = sorted((v for v in eligible if v["copy_id"] == angle["angle_id"]), key=lambda v: -scores[v["variant_id"]])
        if cands:
            picks.append(cands[0])
        else:
            notes.append(f"no QC-passed variant for {angle['angle_id']}")
    remaining = sorted((v for v in eligible if v not in picks), key=lambda v: -scores[v["variant_id"]])
    while len(picks) < 3 and remaining:
        extra = remaining.pop(0)
        picks.append(extra)
        notes.append(f"filled with next best combination {extra['variant_id']}")
    if len(picks) < 3:
        raise ConsolidationError("fewer than 3 QC-passed variants available")
    picks = picks[:3]

    concepts_used = {v["concept_id"] for v in picks}
    other = {v["concept_id"] for v in eligible} - concepts_used
    if len(concepts_used) == 1 and other:
        best_swap = None
        for i, p in enumerate(picks):
            alts = [v for v in eligible if v["copy_id"] == p["copy_id"] and v["concept_id"] in other]
            for alt in alts:
                loss = scores[p["variant_id"]] - scores[alt["variant_id"]]
                if best_swap is None or loss < best_swap[0]:
                    best_swap = (loss, i, alt)
        if best_swap:
            _, i, alt = best_swap
            notes.append(f"swapped {picks[i]['variant_id']} for {alt['variant_id']} so both visual concepts are represented")
            picks[i] = alt

    angle_order = {a["angle_id"]: n for n, a in enumerate(copy_brief["angles"])}
    picks.sort(key=lambda v: angle_order.get(v["copy_id"], 99))
    rationale = ("One variation per copy angle, each paired with its highest pre-scored visual concept"
                 + ("; " + "; ".join(notes) if notes else "") + ".")
    excluded = [vid for vid in variants if vid not in {p["variant_id"] for p in picks}]
    return Consolidation(picks, scores, rationale, excluded)


def build_request(*, envelope: dict, workflow_ref_id: str, to: str, sender: str, game: dict, copy_brief: dict,
                  copy_variants: dict, consolidation: Consolidation, plan: dict, subject_title: str) -> dict:
    copies = {c["copy_id"]: c for c in copy_variants["copy_variants"]}
    angles = {a["angle_id"]: a for a in copy_brief["angles"]}
    wording = {a["variant_id"]: a for a in plan["approaches"]}
    must = set(copy_brief.get("must_include", []))
    variations = []
    for label, v in zip(LABELS, consolidation.picks):
        c, a = copies[v["copy_id"]], angles[v["copy_id"]]
        w = wording.get(v["variant_id"], {})
        if not must.issubset(c["facts_used"]):
            raise ConsolidationError(f"{v['variant_id']} lost must_include facts {sorted(must - set(c['facts_used']))}")
        letter = label[-1]
        variations.append({
            "label": label, "variant_id": v["variant_id"], "copy_id": v["copy_id"], "concept_id": v["concept_id"],
            "approach": w.get("approach") or a["direction"], "objective": a["direction"],
            "target_segment": a.get("target_segment", ""), "hook": c["hook"], "caption": c["caption"],
            "hashtags": c["hashtags"], "overlay": c["overlay"],
            "visual_description": w.get("visual_description", v["concept_id"]), "facts_used": c["facts_used"],
            "assets": v["assets"], "attachment_filenames": [f"{workflow_ref_id}_Variation-{letter}_4x5.jpg"]})
    ctx = plan["context"]
    return {
        **envelope, "variant_ids": [v["variant_id"] for v in consolidation.picks],
        "workflow_ref_id": workflow_ref_id,
        "email": {"to": to, "cc": [], "from": sender,
                  "subject": f"[{workflow_ref_id}] DarkHorse evaluation request: {subject_title}, 3 Instagram variations",
                  "idempotency_key": workflow_ref_id, "status": "queued", "send_attempts": 0, "message_id": None,
                  "provider_message_id": None, "thread_id": None, "sent_at": None, "response_due_at": None,
                  "reminders_sent": 0},
        "context": {"game_summary": ctx["game_summary"], "storyline": ctx["storyline"], "objectives": ctx["objectives"],
                    "key_facts": ctx["key_facts"], "audience": "NBA fans on Instagram, aged 18-35",
                    "requested_panel": requested_panel(game)},
        "variations": variations,
        "deliverables_requested": DELIVERABLES,
        "consolidation": {"selection_rationale": consolidation.rationale, "must_include_preserved": True,
                          "source_variant_ids": [v for v in consolidation.scores],
                          "excluded_variant_ids": consolidation.excluded, "pre_scores": consolidation.scores},
    }


# --- decision ----------------------------------------------------------------------------------

def _score(pv: dict, ranking: list[str]) -> tuple[float, str]:
    if pv.get("overall_score") is not None:
        return float(pv["overall_score"]), "brox_overall_score"
    m = pv.get("metrics") or {}
    if all(k in m for k in METRIC_WEIGHTS):
        return round(sum(m[k] * w for k, w in METRIC_WEIGHTS.items()), 2), "brox_metrics"
    if pv["label"] in ranking:
        return BORDA[ranking.index(pv["label"]) + 1], "ranking_borda"
    return 0.0, "ranking_borda"


@dataclass
class Decision:
    mode: str                       # winner | revise | fallback
    winner_variant_id: str | None
    reason: str
    scorecards: list[dict]


def decide(findings: dict, submitted: dict[str, str], *, threshold: float, revision_cycle: int,
           max_revisions: int, best_previous: tuple[str, float] | None = None,
           diagnosis: dict[str, str] | None = None) -> Decision:
    """`submitted` maps label -> variant_id. `best_previous` is the best (variant_id, score) of earlier cycles."""
    ranking = list(findings.get("ranking") or [])
    cards = []
    for pv in findings["per_variation"]:
        score, source = _score(pv, ranking)
        card = {"variant_id": submitted[pv["label"]], "label": pv["label"], "weighted_score": score,
                "score_source": source, "metrics": pv.get("metrics") or {}}
        for k in ("first_choice_share", "segment_scores", "verbatims"):
            if pv.get(k) is not None:
                card[k] = pv[k]
        cards.append(card)
    order = {lab: i for i, lab in enumerate(ranking)}
    cards.sort(key=lambda c: (order.get(c["label"], 99), -c["weighted_score"]))
    for i, c in enumerate(cards, 1):
        c["rank"] = i
        if diagnosis and c["variant_id"] in diagnosis and i > 1:
            c["loss_diagnosis"] = diagnosis[c["variant_id"]]

    top = cards[0]
    rec = findings.get("recommended_label")
    if rec and rec != top["label"]:
        top = next(c for c in cards if c["label"] == rec)
        note = f" Brox AI recommended {rec} over the top score, so its recommendation is followed."
    else:
        note = ""
    if top["weighted_score"] >= threshold:
        return Decision("winner", top["variant_id"], f"{top['label']} ({top['variant_id']}) scored "
                        f"{top['weighted_score']} (threshold {threshold}).{note}", cards)
    if revision_cycle < max_revisions:
        return Decision("revise", None, f"Best score {top['weighted_score']} is below the threshold {threshold}; "
                        f"revision cycle {revision_cycle + 1} of {max_revisions}.", cards)
    best_id, best_score = top["variant_id"], top["weighted_score"]
    if best_previous and best_previous[1] > best_score:
        best_id, best_score = best_previous
    return Decision("winner", best_id, f"No variation reached {threshold} after {max_revisions} revisions; "
                    f"shipping the best so far ({best_id}, {best_score}), marked below threshold.", cards)


def fallback_decision(request: dict, reason: str) -> Decision:
    """Used when Brox AI is unavailable and the policy is `fallback`: best consolidation pre-score wins."""
    scores = request["consolidation"]["pre_scores"]
    cards = sorted(({"variant_id": v["variant_id"], "label": v["label"], "weighted_score": scores[v["variant_id"]],
                     "score_source": "pre_score_fallback", "metrics": {}} for v in request["variations"]),
                   key=lambda c: -c["weighted_score"])
    for i, c in enumerate(cards, 1):
        c["rank"] = i
    return Decision("fallback", cards[0]["variant_id"], reason, cards)


def library_record(record_id: str, run: dict, decision: Decision, request: dict, judged_by: str) -> dict:
    v = next(x for x in request["variations"] if x["variant_id"] == decision.winner_variant_id)
    assets = {a["format"]: a["storage_path"] for a in v["assets"]}
    score = next(c["weighted_score"] for c in decision.scorecards if c["variant_id"] == decision.winner_variant_id)
    return {"record_id": record_id, "run_id": run["run_id"], "game_id": run["game_id"],
            "variant_id": v["variant_id"], "hook": v["hook"], "caption": v["caption"], "hashtags": v["hashtags"],
            "asset_1x1": assets.get("1x1"), "asset_4x5": assets.get("4x5"), "asset_9x16": assets.get("9x16"),
            "weighted_score": score, "judged_by": judged_by, "status": "ready"}
