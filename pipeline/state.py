"""Run state transitions and the operational event log."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from .db import brox_email_events, runs, utcnow

log = logging.getLogger("darkhorse")

# Pipeline states (docs/01-architecture.md §6)
TRIGGERED = "TRIGGERED"
COLLECTING = "COLLECTING"
BRIEFING = "BRIEFING"
WRITING = "WRITING"
DESIGNING = "DESIGNING"
SAVED = "SAVED"
FAILED = "FAILED"

# Agent 05 operational states (docs/03-tool-guides.md §4.3)
CONSOLIDATING = "CONSOLIDATING"
EMAIL_QUEUED = "EMAIL_QUEUED"
EMAIL_SENDING = "EMAIL_SENDING"
AWAITING_BROX_RESPONSE = "AWAITING_BROX_RESPONSE"
RESPONSE_RECEIVED = "RESPONSE_RECEIVED"
REPORT_INCOMPLETE = "REPORT_INCOMPLETE"
REPORT_PROCESSED = "REPORT_PROCESSED"
EMAIL_SEND_FAILED = "EMAIL_SEND_FAILED"
BROX_TIMEOUT = "BROX_TIMEOUT"
JUDGED = "JUDGED"

Clock = Callable[[], datetime]


def set_run_state(engine: Engine, run_id: str, state: str, game_id: str | None = None,
                  revision_cycle: int | None = None, now: Clock = utcnow) -> None:
    """Update a run's state, creating the run row if it does not exist yet."""
    ts = now()
    values: dict[str, Any] = {"state": state, "updated_at": ts}
    if revision_cycle is not None:
        values["revision_cycle"] = revision_cycle
    with engine.begin() as conn:
        res = conn.execute(update(runs).where(runs.c.run_id == run_id).values(**values))
        if res.rowcount == 0:
            if game_id is None:
                raise ValueError(f"run {run_id} does not exist and no game_id was given")
            conn.execute(insert(runs).values(
                run_id=run_id, game_id=game_id, created_at=ts, **{"revision_cycle": 0, **values}))


def get_run_state(engine: Engine, run_id: str) -> str | None:
    with engine.connect() as conn:
        return conn.execute(select(runs.c.state).where(runs.c.run_id == run_id)).scalar_one_or_none()


def log_event(engine: Engine, event: str, workflow_ref_id: str | None = None, run_id: str | None = None,
              message_id: str | None = None, now: Clock = utcnow, **details: Any) -> None:
    """Record an operational event. `details` must be metadata only (IDs, counts, sizes, reasons)."""
    safe = json.loads(json.dumps(details, default=str)) if details else None
    with engine.begin() as conn:
        conn.execute(insert(brox_email_events).values(
            workflow_ref_id=workflow_ref_id, run_id=run_id, event=event, message_id=message_id,
            details=safe, created_at=now()))
    log.info(json.dumps({"event": event, "workflow_ref_id": workflow_ref_id, "run_id": run_id,
                         "message_id": message_id, **details}, default=str))


def events_for(engine: Engine, workflow_ref_id: str) -> list[str]:
    with engine.connect() as conn:
        rows = conn.execute(select(brox_email_events.c.event)
                            .where(brox_email_events.c.workflow_ref_id == workflow_ref_id)
                            .order_by(brox_email_events.c.id)).all()
    return [r[0] for r in rows]
