"""Reminders and response timeouts for requests awaiting Brox AI."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from sqlalchemy import and_, select, update
from sqlalchemy.engine import Engine

from .. import state
from ..config import BroxEmailConfig
from ..db import as_utc, brox_requests, utcnow
from .gateway import EmailGateway, PermanentSendError, TransientSendError
from .render import build_thread_email


@dataclass
class TimeoutAction:
    workflow_ref_id: str
    action: str           # reminder_sent | reminder_failed | timeout


class TimeoutScheduler:
    def __init__(self, engine: Engine, gateway: EmailGateway, cfg: BroxEmailConfig, now=utcnow,
                 on_timeout: Callable[[str, str], None] | None = None):
        """`on_timeout(workflow_ref_id, policy)` lets the orchestrator apply `hold` or `fallback`."""
        self.engine, self.gateway, self.cfg, self.now = engine, gateway, cfg, now
        self.on_timeout = on_timeout or (lambda ref, policy: None)

    def run_once(self) -> list[TimeoutAction]:
        now = self.now()
        with self.engine.connect() as conn:
            rows = conn.execute(select(brox_requests).where(and_(
                brox_requests.c.status == "sent", brox_requests.c.response_status == "awaiting"))).mappings().all()
        actions = []
        for row in map(dict, rows):
            sent_at, due = as_utc(row["sent_at"]), as_utc(row["response_due_at"])
            if due and now >= due:
                actions.append(self._timeout(row))
            elif (sent_at and row["reminders_sent"] < self.cfg.max_reminders
                  and now >= sent_at + self.cfg.reminder_after):
                actions.append(self._remind(row))
        return actions

    def _remind(self, row: dict) -> TimeoutAction:
        ref, run_id, n = row["workflow_ref_id"], row["run_id"], row["reminders_sent"]
        # claim the reminder slot first so two schedulers can't both send it
        with self.engine.begin() as conn:
            claimed = conn.execute(update(brox_requests).where(and_(
                brox_requests.c.workflow_ref_id == ref, brox_requests.c.reminders_sent == n))
                .values(reminders_sent=n + 1, updated_at=self.now())).rowcount == 1
        if not claimed:
            return TimeoutAction(ref, "reminder_skipped")
        try:
            self.gateway.send(build_thread_email("reminder", {**row, "sent_at": as_utc(row["sent_at"])}, self.cfg))
        except (TransientSendError, PermanentSendError) as exc:
            with self.engine.begin() as conn:      # release the slot so the next tick can retry
                conn.execute(update(brox_requests).where(brox_requests.c.workflow_ref_id == ref)
                             .values(reminders_sent=n, updated_at=self.now()))
            state.log_event(self.engine, "reminder_failed", ref, run_id, now=self.now, error=str(exc)[:200])
            return TimeoutAction(ref, "reminder_failed")
        state.log_event(self.engine, "reminder_sent", ref, run_id, now=self.now, reminder=n + 1)
        return TimeoutAction(ref, "reminder_sent")

    def _timeout(self, row: dict) -> TimeoutAction:
        ref, run_id = row["workflow_ref_id"], row["run_id"]
        with self.engine.begin() as conn:
            changed = conn.execute(update(brox_requests).where(and_(
                brox_requests.c.workflow_ref_id == ref, brox_requests.c.response_status == "awaiting"))
                .values(response_status="timeout", updated_at=self.now())).rowcount == 1
        if not changed:
            return TimeoutAction(ref, "timeout_skipped")
        state.set_run_state(self.engine, run_id, state.BROX_TIMEOUT, now=self.now)
        state.log_event(self.engine, "timeout", ref, run_id, now=self.now, policy=self.cfg.on_timeout, alert=True)
        self.on_timeout(ref, self.cfg.on_timeout)
        return TimeoutAction(ref, "timeout")
