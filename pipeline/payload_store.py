"""Persist and load handoff payloads (one row per run, stage and revision cycle)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import and_, delete, insert, select
from sqlalchemy.engine import Engine

from .contracts import validate
from .db import payloads, utcnow

# stage key -> schema that validates the stored body
STAGE_SCHEMAS = {
    "01": "01_game_data", "02_copy": "02_copy_brief", "02_visual": "02_visual_brief",
    "03": "03_copy_variants", "04": "04_content_variants", "05_request": "05_brox_request",
    "05_report": "05_brox_report", "05": "05_judgment",
}


def save_payload(engine: Engine, run_id: str, stage: str, revision_cycle: int, body: dict[str, Any],
                 now=utcnow) -> None:
    """Validate against the stage's contract, then upsert."""
    if stage in STAGE_SCHEMAS:
        validate(STAGE_SCHEMAS[stage], body)
    with engine.begin() as conn:
        conn.execute(delete(payloads).where(and_(payloads.c.run_id == run_id, payloads.c.stage == stage,
                                                 payloads.c.revision_cycle == revision_cycle)))
        conn.execute(insert(payloads).values(run_id=run_id, stage=stage, revision_cycle=revision_cycle,
                                             body=body, created_at=now()))


def load_payload(engine: Engine, run_id: str, stage: str, revision_cycle: int | None = None) -> dict[str, Any] | None:
    """Load a stage's payload for a cycle, or the latest cycle when revision_cycle is None."""
    q = select(payloads.c.body).where(and_(payloads.c.run_id == run_id, payloads.c.stage == stage))
    if revision_cycle is not None:
        q = q.where(payloads.c.revision_cycle == revision_cycle)
    q = q.order_by(payloads.c.revision_cycle.desc()).limit(1)
    with engine.connect() as conn:
        return conn.execute(q).scalar_one_or_none()
