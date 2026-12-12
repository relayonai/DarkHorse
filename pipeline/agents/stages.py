"""The five stages. Each builds an agent call, validates the output (contract + integrity rules, with
re-prompts), then runs the deterministic side effects (rendering, email, storage) in code."""
from __future__ import annotations

import io
import os
from datetime import datetime
from typing import Any

from PIL import Image

from .. import checks
from ..agent05 import Decision, build_request, consolidate, decide, fallback_decision
from ..brox.ids import ref_from_game_id
from ..brox.service import BroxService
from ..config import PipelineConfig
from ..contracts import content_schema, errors_for, output_schema, property_schema
from ..db import utcnow
from ..memory import query_learnings
from ..payload_store import load_payload, save_payload
from ..storage import BlobStore
from ..visual import Renderer, compose_variants, render_backgrounds, text_zones
from .runtime import AgentCall, AgentRunner, run_validated


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


# The Firecrawl MCP server exposes ~40 tools, several of them paid or with side effects (agent, crawl, monitors,
# jobs, enrichment). Agents 01/02 only need these three.
FIRECRAWL_TOOLS = ("firecrawl_search", "firecrawl_map", "firecrawl_scrape")


FIRECRAWL_MCP = "firecrawl-mcp@3.43.1"     # pinned: an unpinned npx would run whatever was published last


def firecrawl_mcp() -> dict[str, Any]:
    """External Firecrawl MCP server (stdio). Needs FIRECRAWL_API_KEY and Node.js on the host."""
    return {"firecrawl": {"type": "stdio", "command": "npx", "args": ["-y", FIRECRAWL_MCP],
                          "env": {"FIRECRAWL_API_KEY": os.environ.get("FIRECRAWL_API_KEY", "")}}}


class Stages:
    def __init__(self, cfg: PipelineConfig, runner: AgentRunner, blobs: BlobStore, renderer: Renderer,
                 brox: BroxService, engine, mcp_web: dict[str, Any] | None = None, now=utcnow):
        self.cfg, self.runner, self.blobs, self.renderer, self.brox, self.engine = cfg, runner, blobs, renderer, brox, engine
        self.mcp_web = firecrawl_mcp() if mcp_web is None else mcp_web
        self.now = now

    # --- helpers ------------------------------------------------------------------------------
    def envelope(self, run: dict, producer: str, cycle: int, variant_ids: list[str] | None = None) -> dict:
        return {"schema_version": "1.0", "run_id": run["run_id"], "game_id": run["game_id"],
                "timestamp": iso(self.now()), "status": "ok", "producer": producer, "revision_cycle": cycle,
                "variant_ids": variant_ids or []}

    def _run(self, call: AgentCall, validate) -> dict:
        return run_validated(self.runner, call, lambda d, _: validate(d), self.cfg.agents.output_retries).data

    def _web_tools(self) -> tuple[dict, list[str]]:
        allowed: list[str] = []
        for name in self.mcp_web:
            if name == "firecrawl":
                allowed += [f"mcp__firecrawl__{tool}" for tool in FIRECRAWL_TOOLS]
            else:
                allowed.append(f"mcp__{name}")
        return (self.mcp_web, allowed)

    # --- 01 Scout -----------------------------------------------------------------------------
    def scout(self, run: dict) -> dict:
        trigger = run.get("trigger") or {}
        servers, allowed = self._web_tools()
        env = self.envelope(run, "agent_01_scout", 0)

        def full(data):
            return {**env, **data}

        def validate(data, tool_calls):
            errs = errors_for("01_game_data", full(data))
            if errs:
                return errs
            return checks.game_data(full(data)) + (checks.scraped_sources(data, tool_calls) if tool_calls is not None else [])

        result = run_validated(self.runner, AgentCall(
            "scout", "Collect and verify the game data for this game (run stage 01).",
            {"game_id": run["game_id"], "trigger_hint": trigger.get("hint"), "source_urls": trigger.get("source_urls", [])},
            content_schema("01_game_data"), servers, allowed), validate, self.cfg.agents.output_retries)
        data, times = result.data, checks.scrape_times(result.tool_calls or [])
        for source in data["sources"]:           # the agent has no clock: use the time of the scrape itself
            source["fetched_at"] = times.get(checks.page_key(source["url"])) or source["fetched_at"]
        return full(data)

    # --- 02 Strategist ------------------------------------------------------------------------
    def strategist(self, run: dict, cycle: int, game: dict, revision_notes: list[dict]) -> tuple[dict, dict, str]:
        servers, allowed = self._web_tools()
        schema = output_schema("02_briefs_output")
        schema["properties"]["copy_brief"] = content_schema("02_copy_brief")
        schema["properties"]["visual_brief"] = content_schema("02_visual_brief")
        env = self.envelope(run, "agent_02_strategist", cycle)

        def payloads(data):
            return {**env, **data["copy_brief"]}, {**env, **data["visual_brief"]}

        def validate(data, tool_calls):
            if not isinstance(data.get("copy_brief"), dict) or not isinstance(data.get("visual_brief"), dict):
                return ["output needs copy_brief and visual_brief objects"]
            cb, vb = payloads(data)
            errs = errors_for("02_copy_brief", cb) + errors_for("02_visual_brief", vb)
            if errs:
                return errs
            errs = checks.copy_brief(cb) + checks.visual_brief(vb, [a["angle_id"] for a in cb["angles"]])
            if tool_calls is not None:
                errs += checks.scraped_facts(cb, {s["url"] for s in game["sources"]}
                                             | {c["url"] for c in tool_calls if c.get("completed") and c.get("url")
                                                and c["tool"].endswith("scrape")})
            if len(cb["angles"]) != self.cfg.n_angles:
                errs.append(f"need exactly {self.cfg.n_angles} angles, got {len(cb['angles'])}")
            if len(vb["concepts"]) != self.cfg.n_concepts:
                errs.append(f"need exactly {self.cfg.n_concepts} concepts, got {len(vb['concepts'])}")
            return errs

        data = run_validated(self.runner, AgentCall(
            "strategist", f"Write the copy brief and the visual brief for this game (run stage 02, revision cycle {cycle}). "
            f"Exactly {self.cfg.n_angles} angles and {self.cfg.n_concepts} visual concepts.",
            {"game_data": game, "learnings": query_learnings(self.engine, min_confidence=0.6),
             "revision_notes": revision_notes}, schema, servers, allowed), validate, self.cfg.agents.output_retries).data
        cb, vb = payloads(data)
        return cb, vb, data.get("storyline_type", "general")

    # --- 03 Voice -----------------------------------------------------------------------------
    def voice(self, run: dict, cycle: int, brief: dict) -> dict:
        env = self.envelope(run, "agent_03_voice", cycle, [a["angle_id"] for a in brief["angles"]])

        def validate(data):
            full = {**env, **data}
            return errors_for("03_copy_variants", full) or checks.copy_variants(full, brief)

        data = self._run(AgentCall(
            "voice", f"Write one copy variant per angle (run stage 03, revision cycle {cycle}).",
            {"copy_brief": brief, "learnings": query_learnings(self.engine, min_confidence=0.6)},
            content_schema("03_copy_variants")), validate)
        return {**env, **data}

    # --- 04 Designer --------------------------------------------------------------------------
    def designer(self, run: dict, cycle: int, visual: dict, copy: dict) -> dict:
        serves = {c["concept_id"]: c["angle_ids"] for c in visual["concepts"]}
        overlays = {cid: [c["overlay"] for c in copy["copy_variants"] if c["copy_id"] in angles]
                    for cid, angles in serves.items()}
        rid = run["run_id"]
        plan = load_payload(self.engine, rid, "04_plan", cycle)      # a resumed stage keeps its plan and its images
        if not plan:
            plan = self._run(AgentCall(
                "designer", f"Write the render plan for every visual concept (run stage 04, revision cycle {cycle}). "
                "Backgrounds must be text-free; text is composited by code afterwards.",
                {"visual_brief": visual, "overlays": overlays,
                 "text_zones_percent": {cid: text_zones(o, self.cfg) for cid, o in overlays.items()},
                 "routes": list(self.cfg.fal_routes)},
                output_schema("04_render_plan")),
                lambda d: errors_for("04_render_plan", d) or checks.render_plan(d, visual))
            save_payload(self.engine, rid, "04_plan", cycle, plan, now=self.now)
        run_dir = f"runs/{rid}/c{cycle}"
        inspect = (lambda items: self.inspect(items, visual, overlays)) if self.cfg.vision_qc else None
        backgrounds = render_backgrounds(plan, self.cfg, self.renderer, self.blobs, run_dir, inspect=inspect,
                                         overlays=overlays, palette=visual["palette"])
        variants = compose_variants(plan, copy["copy_variants"], backgrounds, self.cfg, self.blobs, run_dir, serves)
        if sum(v["qc"]["passed"] for v in variants) < 3:
            save_payload(self.engine, rid, "04_plan", cycle, {}, now=self.now)      # a retry starts from a new plan
            raise RuntimeError("fewer than 3 variants passed QC: " + "; ".join(
                f"{b['concept_id']}_{b['format']}: {', '.join(b['problems'])}" for b in backgrounds if b["problems"]))
        return {**self.envelope(run, "agent_04_designer", cycle, [v["variant_id"] for v in variants]),
                "backgrounds": backgrounds, "variants": variants}

    def inspect(self, items: list[dict], visual: dict, overlays: dict[str, list[dict]]) -> dict[str, dict]:
        """Agent 04b looks at the rendered backgrounds and reports what is in them."""
        subjects = {c["concept_id"]: c["subject"] for c in visual["concepts"]}
        ids = [i["image_id"] for i in items]
        images = []
        for i in items:
            img = Image.open(io.BytesIO(self.blobs.get(i["path"]))).convert("RGB")
            img.thumbnail((1568, 1568))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=90)
            images.append((i["image_id"], buf.getvalue()))

        def validate(d):
            errs = errors_for("04_inspection", d)
            if errs:
                return errs
            got = [v["image_id"] for v in d["images"]]
            errs = [] if sorted(got) == sorted(ids) else [f"need exactly one entry per image {ids}, got {got}"]
            return errs + [f"{v['image_id']}: box {f['box']} must be [left, top, right, bottom]" for v in d["images"]
                           for f in v["focal_boxes"] if f["box"][0] >= f["box"][2] or f["box"][1] >= f["box"][3]]

        data = self._run(AgentCall(
            "inspector", f"Check these {len(ids)} rendered backgrounds before text is added.",
            {"images": [{"image_id": i["image_id"],
                         "expected": ("an empty abstract arena backdrop without people" if i["safe_fallback"]
                                      else subjects[i["concept_id"]]),
                         "headlines": [o["headline"] for o in overlays[i["concept_id"]]]} for i in items]},
            output_schema("04_inspection"), images=images), validate)
        return {v["image_id"]: v for v in data["images"]}

    # --- 05 Judge, Phase A --------------------------------------------------------------------
    def judge_request(self, run: dict, cycle: int, game: dict, brief: dict, copy: dict, stage04: dict) -> dict:
        variants = [{"variant_id": v["variant_id"], "copy_id": v["copy_id"], "concept_id": v["concept_id"],
                     "qc_passed": v["qc"]["passed"]} for v in stage04["variants"]]
        expected = {v["variant_id"] for v in variants}

        def validate(d):
            errs = errors_for("05_consolidation_plan", d)
            if errs:
                return errs
            missing = expected - {p["variant_id"] for p in d["pre_scores"]}
            return [f"pre_scores missing for {sorted(missing)}"] if missing else []

        plan = self._run(AgentCall(
            "judge", "Phase A: give every variant a pre-score and a one-line approach, and summarise the context "
            "for Brox AI. Code selects the three variations and sends the email.",
            {"game_data": game, "copy_brief": brief, "copy_variants": copy, "variants": variants,
             "learnings": query_learnings(self.engine, min_confidence=0.6)},
            output_schema("05_consolidation_plan")), validate)
        cons = consolidate(brief, stage04, plan)
        g = game["game"]
        title = f"{g['away']['name'].split()[-1]} @ {g['home']['name'].split()[-1]} ({g['date']})"
        payload = build_request(
            envelope=self.envelope(run, "agent_05_judge", cycle), workflow_ref_id=ref_from_game_id(run["game_id"], cycle),
            to=self.brox.cfg.to, sender=self.brox.cfg.sender, game=g, copy_brief=brief, copy_variants=copy,
            consolidation=cons, plan=plan, subject_title=title)
        return payload

    # --- 05 Judge, Phase B --------------------------------------------------------------------
    def judge_report(self, run: dict, cycle: int, request: dict) -> dict:
        ref = request["workflow_ref_id"]
        response = self.brox.tools.brox_get_response(ref)
        schema = output_schema("05_phase_b_output")
        for key in ("validation", "findings", "extraction"):
            schema["properties"][key] = property_schema("05_brox_report", key)
        schema["properties"]["learnings"] = property_schema("05_judgment", "learnings")
        return self._run(AgentCall(
            "judge", "Phase B: validate Brox AI's reply, extract the findings, diagnose the losing variations and write "
            "learnings. List anything missing in validation.missing, worded for a follow-up email.",
            {"brox_response": response, "submitted_variations": [
                {k: v[k] for k in ("label", "variant_id", "approach", "hook", "overlay")} for v in request["variations"]],
             "threshold": self.cfg.threshold, "revision_cycle": cycle, "max_revisions": self.cfg.max_revisions},
            schema), lambda d: self._phase_b_errors(d, request))

    @staticmethod
    def _phase_b_errors(d: dict, request: dict) -> list[str]:
        errs = errors_for("05_phase_b_output", d)
        if errs:
            return errs
        labels = {v["label"]: v["variant_id"] for v in request["variations"]}
        for pv in d["findings"].get("per_variation", []):
            if labels.get(pv.get("label")) != pv.get("variant_id"):
                errs.append(f"{pv.get('label')} must map to variant {labels.get(pv.get('label'))}")
        return errs

    def build_report(self, run: dict, cycle: int, request: dict, phase_b: dict) -> dict:
        response = self.brox.tools.brox_get_response(request["workflow_ref_id"])
        latest = response["replies"][-1]
        atts = [{k: a.get(k) for k in ("filename", "mime_type", "size_bytes", "sha256", "storage_path", "accepted")}
                | ({"rejection_reason": a["rejection_reason"]} if a.get("rejection_reason") else {})
                | {"text_extracted": bool(a.get("text"))}
                for r in response["replies"] for a in r["attachments"]]
        source = {"message_id": latest["message_id"], "thread_id": latest["thread_id"] or "", "from": latest["from"],
                  "subject": latest["subject"], "received_at": latest["received_at"].replace("+00:00", "Z"),
                  "matched_by": latest["matched_by"], "sender_verified": latest["sender_verified"],
                  "auth_results": latest["auth_results"] or {}, "raw_body_path": latest["raw_body_path"]}
        validation = dict(phase_b["validation"])
        validation["follow_ups_sent"] = response["follow_ups_sent"]
        return {**self.envelope(run, "agent_05_judge", cycle, request["variant_ids"]),
                "report_id": f"brox_rpt_{run['run_id']}_c{cycle}", "workflow_ref_id": request["workflow_ref_id"],
                "source_email": source, "attachments": atts, "validation": validation,
                "findings": phase_b["findings"], "extraction": phase_b["extraction"]}

    def judgment(self, run: dict, cycle: int, request: dict, decision: Decision, report: dict | None,
                 phase_b: dict | None, brox_row: dict, status: str = "completed") -> dict:
        submitted = {v["label"]: v["variant_id"] for v in request["variations"]}
        session = {"method": "email", "status": status, "workflow_ref_id": request["workflow_ref_id"],
                   "reminders_sent": brox_row.get("reminders_sent") or 0, "submitted_labels": submitted}
        if brox_row.get("message_id"):
            session["request_message_id"] = brox_row["message_id"]
        if brox_row.get("thread_id"):
            session["thread_id"] = brox_row["thread_id"]
        if brox_row.get("sent_at"):
            sent = brox_row["sent_at"]
            session["started_at"] = iso(sent if sent.tzinfo else sent.replace(tzinfo=self.now().tzinfo))
        if report:
            session.update(report_id=report["report_id"], response_message_id=report["source_email"]["message_id"],
                           completed_at=iso(self.now()))
        j = {**self.envelope(run, "agent_05_judge", cycle, request["variant_ids"]),
             "decision": {"mode": decision.mode, "winner_variant_id": decision.winner_variant_id,
                          "threshold": self.cfg.threshold, "reason": decision.reason},
             "brox_session": session, "scorecards": decision.scorecards,
             "revision_notes": (phase_b or {}).get("revision_notes", []) if decision.mode == "revise" else [],
             "learnings": (phase_b or {}).get("learnings", []), "library_record_id": None}
        reported = ((report or {}).get("findings") or {}).get("panel_reported") or {}
        if reported.get("segments"):
            weights = {s["segment"]: s["weight"] for s in request["context"].get("requested_panel", [])}
            j["panel"] = {"size": reported.get("size", 0), "segments": [
                {"segment": s.get("segment", "unknown"), "count": s.get("count", 0),
                 "weight": weights.get(s.get("segment"), 0)} for s in reported["segments"]]}
        return j

    def decide(self, cycle: int, request: dict, phase_b: dict, best_previous) -> Decision:
        submitted = {v["label"]: v["variant_id"] for v in request["variations"]}
        diag = {d["variant_id"]: d["diagnosis"] for d in phase_b.get("loss_diagnosis", [])}
        return decide(phase_b["findings"], submitted, threshold=self.cfg.threshold, revision_cycle=cycle,
                      max_revisions=self.cfg.max_revisions, best_previous=best_previous, diagnosis=diag)

    @staticmethod
    def fallback(request: dict, reason: str) -> Decision:
        return fallback_decision(request, reason)
