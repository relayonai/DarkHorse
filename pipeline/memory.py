"""Learnings memory (feeds Agents 02/03) and the content library (the final output)."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import and_, delete, insert, select, update
from sqlalchemy.engine import Engine

from .db import judgments, learnings, library, utcnow


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


def query_learnings(engine: Engine, storyline_type: str | None = None, min_confidence: float = 0.0,
                    limit: int = 20) -> list[dict[str, Any]]:
    q = select(learnings).where(learnings.c.confidence >= min_confidence)
    if storyline_type:
        q = q.where((learnings.c.storyline_type == storyline_type) | learnings.c.storyline_type.is_(None))
    q = q.order_by(learnings.c.confidence.desc(), learnings.c.last_seen.desc()).limit(limit)
    with engine.connect() as conn:
        rows = conn.execute(q).mappings().all()
    return [{"pattern": r["pattern"], "dimension": r["dimension"], "outcome": r["outcome"],
             "confidence": float(r["confidence"]), "times_confirmed": r["times_confirmed"],
             "storyline_type": r["storyline_type"]} for r in rows]


def merge_learnings(engine: Engine, items: list[dict[str, Any]], storyline_type: str | None, now=utcnow) -> None:
    """Same pattern + dimension: a matching outcome raises confidence, a contradiction lowers it."""
    with engine.begin() as conn:
        existing = conn.execute(select(learnings)).mappings().all()
        index = {(_norm(r["pattern"]), r["dimension"]): r for r in existing}
        for item in items:
            key = (_norm(item["pattern"]), item.get("dimension"))
            row = index.get(key)
            if row is None:
                conn.execute(insert(learnings).values(
                    pattern=item["pattern"], dimension=item.get("dimension"), outcome=item["outcome"],
                    evidence=item["evidence"], confidence=item["confidence"], storyline_type=storyline_type,
                    times_confirmed=1, first_seen=now(), last_seen=now()))
                continue
            old = float(row["confidence"])
            if row["outcome"] == item["outcome"]:
                conf, times = min(0.95, max(old, item["confidence"]) + 0.05), row["times_confirmed"] + 1
            else:
                conf, times = max(0.05, old - 0.15), row["times_confirmed"]
            conn.execute(update(learnings).where(learnings.c.id == row["id"]).values(
                confidence=round(conf, 3), times_confirmed=times, evidence=item["evidence"], last_seen=now()))


def save_judgment(engine: Engine, run_id: str, revision_cycle: int, judgment: dict[str, Any], now=utcnow) -> None:
    with engine.begin() as conn:
        conn.execute(delete(judgments).where(and_(judgments.c.run_id == run_id,
                                                  judgments.c.revision_cycle == revision_cycle)))
        conn.execute(insert(judgments).values(run_id=run_id, revision_cycle=revision_cycle,
                                              decision=judgment["decision"], scorecards=judgment["scorecards"],
                                              brox_session=judgment["brox_session"], created_at=now()))


def save_library_record(engine: Engine, record: dict[str, Any], now=utcnow) -> str:
    with engine.begin() as conn:
        exists = conn.execute(select(library.c.record_id).where(library.c.record_id == record["record_id"])).first()
        if exists:
            return record["record_id"]          # idempotent: a retried save never duplicates the post
        conn.execute(insert(library).values(**record, created_at=now()))
    return record["record_id"]


def library_records(engine: Engine, status: str | None = None) -> list[dict[str, Any]]:
    q = select(library).order_by(library.c.created_at.desc())
    if status:
        q = q.where(library.c.status == status)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(q).mappings().all()]
