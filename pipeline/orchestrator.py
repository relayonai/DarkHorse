"""Run state machine: TRIGGERED → COLLECTING → BRIEFING → WRITING → DESIGNING → CONSOLIDATING →
(email) AWAITING_BROX_RESPONSE → RESPONSE_RECEIVED → SAVED, with revision cycles, fallbacks and resume.

State lives in the database after every transition, so a crash resumes from the last completed stage.
While a run waits for Brox AI it holds no worker: the inbox monitor calls `on_brox_matched`.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from . import state
from .agent05 import library_record
from .agents.runtime import PendingAgentCall
from .agents.stages import Stages
from .brox.outbox import DuplicateRequestError
from .db import brox_requests, runs, utcnow
from .memory import merge_learnings, save_judgment, save_library_record
from .payload_store import load_payload, save_payload

log = logging.getLogger("darkhorse.orchestrator")

WAITING_FOR_AGENT = "WAITING_FOR_AGENT"   # returned by advance(), never stored: the run keeps its state
WAITING = {state.EMAIL_QUEUED, state.EMAIL_SENDING, state.AWAITING_BROX_RESPONSE}
TERMINAL = {state.SAVED, state.FAILED}


class Orchestrator:
    def __init__(self, engine: Engine, stages: Stages, now=utcnow):
        self.engine, self.stages, self.now = engine, stages, now
        self.brox = stages.brox
        self.pending: PendingAgentCall | None = None

    # --- run bookkeeping ---------------------------------------------------------------------
    def run(self, run_id: str) -> dict[str, Any]:
        with self.engine.connect() as conn:
            row = conn.execute(select(runs).where(runs.c.run_id == run_id)).mappings().first()
        if not row:
            raise KeyError(run_id)
        return dict(row)

    def _set(self, run_id: str, new_state: str, **values) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(runs).where(runs.c.run_id == run_id)
                         .values(state=new_state, updated_at=self.now(), **values))
        log.info("run %s -> %s", run_id, new_state)

    def start_run(self, game_id: str, trigger_hint: str | None = None, source_urls: list[str] | None = None,
                  run_id: str | None = None) -> str:
        run_id = run_id or f"run_{game_id[:10].replace('-', '')}_{game_id[11:].replace('@', '-').lower()}"
        state.set_run_state(self.engine, run_id, state.TRIGGERED, game_id=game_id, revision_cycle=0, now=self.now)
        with self.engine.begin() as conn:
            conn.execute(update(runs).where(runs.c.run_id == run_id).values(
                trigger={"hint": trigger_hint, "source_urls": source_urls or []}, errors=None))
        return run_id

    # --- main loop ---------------------------------------------------------------------------
    def advance(self, run_id: str) -> str:
        """Run stages until the run waits for Brox AI, finishes, or fails. Returns the resulting state."""
        while True:
            run = self.run(run_id)
            current = run["state"]
            if current in TERMINAL or current in WAITING:
                return current
            if current == state.BROX_TIMEOUT:
                return current                 # `hold`: keep waiting; `fallback` is applied by on_timeout
            try:
                self._step(run)
            except PendingAgentCall as pend:
                log.info("run %s parked in %s: %s", run_id, current, pend)
                self.pending = pend
                return WAITING_FOR_AGENT
            except Exception as exc:  # noqa: BLE001 - recorded, run marked FAILED, can be retried
                log.exception("run %s failed in %s", run_id, current)
                self._set(run_id, state.FAILED, errors={"failed_state": current, "error": f"{type(exc).__name__}: {exc}"[:1000]})
                return state.FAILED

    def retry(self, run_id: str) -> str:
        run = self.run(run_id)
        if run["state"] != state.FAILED:
            return run["state"]
        self._set(run_id, (run["errors"] or {}).get("failed_state", state.TRIGGERED), errors=None)
        return self.advance(run_id)

    def _step(self, run: dict) -> None:
        rid, cycle, s = run["run_id"], run["revision_cycle"], run["state"]
        st = self.stages
        if s == state.TRIGGERED:
            self._set(rid, state.COLLECTING)
        elif s == state.COLLECTING:
            save_payload(self.engine, rid, "01", 0, st.scout(run), now=self.now)
            self._set(rid, state.BRIEFING)
        elif s == state.BRIEFING:
            notes = self._revision_notes(rid, cycle)
            cb, vb, storyline = st.strategist(run, cycle, load_payload(self.engine, rid, "01", 0), notes)
            save_payload(self.engine, rid, "02_copy", cycle, cb, now=self.now)
            save_payload(self.engine, rid, "02_visual", cycle, vb, now=self.now)
            trig = dict(run.get("trigger") or {}, storyline_type=storyline)
            self._set(rid, state.WRITING, trigger=trig)
        elif s == state.WRITING:
            brief = load_payload(self.engine, rid, "02_copy", cycle)
            save_payload(self.engine, rid, "03", cycle, st.voice(run, cycle, brief), now=self.now)
            self._set(rid, state.DESIGNING)
        elif s == state.DESIGNING:
            visual = load_payload(self.engine, rid, "02_visual", cycle)
            copy = load_payload(self.engine, rid, "03", cycle)
            save_payload(self.engine, rid, "04", cycle, st.designer(run, cycle, visual, copy), now=self.now)
            self._set(rid, state.CONSOLIDATING)
        elif s == state.CONSOLIDATING:
            self._phase_a(run)
        elif s in (state.RESPONSE_RECEIVED, state.REPORT_INCOMPLETE):
            self._phase_b(run)
        elif s == state.EMAIL_SEND_FAILED:
            self._send_failed(run)
        elif s == state.REPORT_PROCESSED:
            self._decide_and_judge(run)
        elif s == state.JUDGED:
            self._finish_from_judgment(run)
        else:
            raise RuntimeError(f"no transition from state {s}")

    # --- Agent 05 -----------------------------------------------------------------------------
    def _phase_a(self, run: dict) -> None:
        rid, cycle = run["run_id"], run["revision_cycle"]
        existing = self.brox.tools.brox_request_status(rid, cycle)
        if existing["status"] != "none":           # never build a second request for the same cycle
            state.set_run_state(self.engine, rid, {"sent": state.AWAITING_BROX_RESPONSE, "failed": state.EMAIL_SEND_FAILED}
                                .get(existing["status"], state.EMAIL_QUEUED), now=self.now)
            return
        payload = self.stages.judge_request(run, cycle, load_payload(self.engine, rid, "01", 0),
                                            load_payload(self.engine, rid, "02_copy", cycle),
                                            load_payload(self.engine, rid, "03", cycle),
                                            load_payload(self.engine, rid, "04", cycle))
        save_payload(self.engine, rid, "05_request", cycle, payload, now=self.now)
        try:
            self.brox.tools.brox_send_request(payload)   # sets AWAITING / EMAIL_QUEUED / EMAIL_SEND_FAILED
        except DuplicateRequestError:
            pass

    def _phase_b(self, run: dict) -> None:
        rid, cycle = run["run_id"], run["revision_cycle"]
        request = load_payload(self.engine, rid, "05_request", cycle)
        phase_b = self.stages.judge_report(run, cycle, request)
        report = self.stages.build_report(run, cycle, request, phase_b)
        v = report["validation"]
        if not v["complete"]:
            out = self.brox.tools.brox_send_follow_up(request["workflow_ref_id"], v["missing"] or ["the missing items"])
            if out["status"] == "sent":
                return                                  # back to AWAITING_BROX_RESPONSE
            if not report["findings"].get("ranking"):
                raise RuntimeError("Brox AI report is incomplete, follow-ups are used up and it has no ranking")
        save_payload(self.engine, rid, "05_phase_b", cycle, phase_b, now=self.now)
        save_payload(self.engine, rid, "05_report", cycle, report, now=self.now)
        self.brox.tools.brox_store_report(report)          # -> REPORT_PROCESSED
        self._decide_and_judge(self.run(rid))

    def _decide_and_judge(self, run: dict) -> None:
        rid, cycle = run["run_id"], run["revision_cycle"]
        request = load_payload(self.engine, rid, "05_request", cycle)
        phase_b = load_payload(self.engine, rid, "05_phase_b", cycle)
        report = load_payload(self.engine, rid, "05_report", cycle)
        decision = self.stages.decide(cycle, request, phase_b, self._best_previous(rid, cycle))
        judgment = self.stages.judgment(run, cycle, request, decision, report, phase_b,
                                        self.brox.outbox.get(request["workflow_ref_id"]))
        self._apply_judgment(run, request, judgment, judged_by="brox_ai_email")

    def _send_failed(self, run: dict) -> None:
        if self.brox.cfg.on_send_failure != "fallback":
            self._set(run["run_id"], state.FAILED, errors={"failed_state": state.EMAIL_SEND_FAILED,
                                                          "error": "Brox AI request could not be sent (policy: hold)"})
            return
        self._apply_fallback(run, "Brox AI request could not be sent; on_send_failure is fallback.", "failed")

    def _apply_fallback(self, run: dict, reason: str, status: str) -> None:
        rid, cycle = run["run_id"], run["revision_cycle"]
        request = load_payload(self.engine, rid, "05_request", cycle)
        decision = self.stages.fallback(request, reason)
        row = self.brox.outbox.get(request["workflow_ref_id"]) or {}
        judgment = self.stages.judgment(run, cycle, request, decision, None, None, row, status=status)
        with self.engine.begin() as conn:
            conn.execute(update(brox_requests).where(brox_requests.c.workflow_ref_id == request["workflow_ref_id"])
                         .values(response_status="fallback_applied", updated_at=self.now()))
        self._apply_judgment(run, request, judgment, judged_by="fallback_pre_score")

    def _apply_judgment(self, run: dict, request: dict, judgment: dict, judged_by: str) -> None:
        rid, cycle = run["run_id"], run["revision_cycle"]
        mode = judgment["decision"]["mode"]
        if mode in ("winner", "fallback"):
            judgment["library_record_id"] = f"lib_{rid}_{judgment['decision']['winner_variant_id']}"
        save_payload(self.engine, rid, "05", cycle, judgment, now=self.now)
        save_judgment(self.engine, rid, cycle, judgment, now=self.now)
        merge_learnings(self.engine, judgment["learnings"], (run.get("trigger") or {}).get("storyline_type"), now=self.now)
        state.set_run_state(self.engine, rid, state.JUDGED, now=self.now)
        self._finish_from_judgment(self.run(rid))

    def _finish_from_judgment(self, run: dict) -> None:
        rid, cycle = run["run_id"], run["revision_cycle"]
        judgment = load_payload(self.engine, rid, "05", cycle)
        if judgment is None:
            raise RuntimeError("no judgment stored for this cycle")
        mode = judgment["decision"]["mode"]
        if mode == "revise":
            targets = {n["target"] for n in judgment.get("revision_notes", [])}
            nxt = cycle + 1
            if targets and targets <= {"agent_04_designer"}:     # only visuals change: reuse briefs and copy
                for stage in ("02_copy", "02_visual", "03"):
                    body = dict(load_payload(self.engine, rid, stage, cycle), revision_cycle=nxt)
                    save_payload(self.engine, rid, stage, nxt, body, now=self.now)
                self._set(rid, state.DESIGNING, revision_cycle=nxt)
            else:
                self._set(rid, state.BRIEFING, revision_cycle=nxt)
            return
        winner = judgment["decision"]["winner_variant_id"]
        request = self._request_for(rid, winner) or load_payload(self.engine, rid, "05_request", cycle)
        cards = [c for k in range(cycle, -1, -1) for c in (load_payload(self.engine, rid, "05", k) or {}).get("scorecards", [])]
        view = SimpleNamespace(winner_variant_id=winner, scorecards=cards)
        record = library_record(judgment["library_record_id"], run, view, request,
                                "fallback_pre_score" if mode == "fallback" else "brox_ai_email")
        save_library_record(self.engine, record, now=self.now)
        self._set(rid, state.SAVED)

    # --- helpers ------------------------------------------------------------------------------
    def _revision_notes(self, rid: str, cycle: int) -> list[dict]:
        if cycle == 0:
            return []
        prev = load_payload(self.engine, rid, "05", cycle - 1) or {}
        return prev.get("revision_notes", [])

    def _best_previous(self, rid: str, cycle: int) -> tuple[str, float] | None:
        best = None
        for c in range(cycle):
            j = load_payload(self.engine, rid, "05", c)
            if not j:
                continue
            for card in j["scorecards"]:
                if best is None or card["weighted_score"] > best[1]:
                    best = (card["variant_id"], card["weighted_score"], c)
        return (best[0], best[1]) if best else None

    def _request_for(self, rid: str, variant_id: str) -> dict | None:
        """The request (any cycle) that submitted this variant: the best-so-far may come from an earlier cycle."""
        run = self.run(rid)
        for c in range(run["revision_cycle"], -1, -1):
            req = load_payload(self.engine, rid, "05_request", c)
            if req and any(v["variant_id"] == variant_id for v in req["variations"]):
                return req
        return None

    # --- callbacks from the Brox AI email channel ----------------------------------------------
    def _run_for_ref(self, ref: str) -> str | None:
        with self.engine.connect() as conn:
            return conn.execute(select(brox_requests.c.run_id).where(brox_requests.c.workflow_ref_id == ref)).scalar_one_or_none()

    def on_brox_matched(self, workflow_ref_id: str, response_id: str) -> None:
        rid = self._run_for_ref(workflow_ref_id)
        if rid:
            self.advance(rid)

    def on_timeout(self, workflow_ref_id: str, policy: str) -> None:
        rid = self._run_for_ref(workflow_ref_id)
        if rid and policy == "fallback":
            self._apply_fallback(self.run(rid), "No Brox AI response before the timeout; on_timeout is fallback.", "timeout")
