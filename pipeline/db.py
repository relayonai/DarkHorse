"""Database schema (single source of truth) and engine helpers.

The same metadata runs on Postgres/Supabase in production and on SQLite in tests.
`scripts/generate_schema_sql.py` renders it to `supabase/migrations/0001_init.sql`.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine

metadata = MetaData()

JSONType = JSON().with_variant(JSONB(), "postgresql")
BigId = BigInteger().with_variant(Integer(), "sqlite")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(name: str, nullable: bool = True, default=None) -> Column:
    server_default = func.now() if default is not None else None
    return Column(name, DateTime(timezone=True), nullable=nullable, default=default, server_default=server_default)


# --- Pipeline core ---------------------------------------------------------------------------

runs = Table(
    "runs", metadata,
    Column("run_id", String, primary_key=True),
    Column("game_id", String, nullable=False),
    Column("state", String, nullable=False),
    Column("revision_cycle", Integer, nullable=False, default=0, server_default=text("0")),
    Column("trigger", JSONType),
    Column("cost", JSONType),
    Column("errors", JSONType),
    _ts("created_at", False, utcnow),
    _ts("updated_at", False, utcnow),
)

payloads = Table(
    "payloads", metadata,
    Column("run_id", String, ForeignKey("runs.run_id"), primary_key=True),
    Column("stage", String, primary_key=True),
    Column("revision_cycle", Integer, primary_key=True),
    Column("body", JSONType, nullable=False),
    _ts("created_at", False, utcnow),
)

variants = Table(
    "variants", metadata,
    Column("run_id", String, ForeignKey("runs.run_id"), primary_key=True),
    Column("variant_id", String, primary_key=True),
    Column("revision_cycle", Integer, primary_key=True),
    Column("copy", JSONType),
    Column("concept_id", String),
    Column("assets", JSONType),
    Column("qc", JSONType),
)

judgments = Table(
    "judgments", metadata,
    Column("run_id", String, ForeignKey("runs.run_id"), primary_key=True),
    Column("revision_cycle", Integer, primary_key=True),
    Column("decision", JSONType),
    Column("scorecards", JSONType),
    Column("brox_session", JSONType),
    _ts("created_at", False, utcnow),
)

learnings = Table(
    "learnings", metadata,
    Column("id", BigId, primary_key=True, autoincrement=True),
    Column("pattern", Text, nullable=False),
    Column("dimension", String),
    Column("outcome", String),
    Column("evidence", Text),
    Column("confidence", Numeric),
    Column("storyline_type", String),
    Column("times_confirmed", Integer, nullable=False, default=1, server_default=text("1")),
    _ts("first_seen", False, utcnow),
    _ts("last_seen", False, utcnow),
)

library = Table(
    "library", metadata,
    Column("record_id", String, primary_key=True),
    Column("run_id", String, ForeignKey("runs.run_id")),
    Column("game_id", String),
    Column("variant_id", String),
    Column("hook", Text),
    Column("caption", Text),
    Column("hashtags", JSONType),
    Column("asset_1x1", String),
    Column("asset_4x5", String),
    Column("asset_9x16", String),
    Column("weighted_score", Numeric),
    Column("judged_by", String),
    Column("status", String, nullable=False, default="ready", server_default=text("'ready'")),
    _ts("created_at", False, utcnow),
)

# --- Brox AI email channel (Agent 05) ---------------------------------------------------------

brox_requests = Table(
    "brox_requests", metadata,
    Column("workflow_ref_id", String, primary_key=True),          # idempotency key
    Column("run_id", String, ForeignKey("runs.run_id"), nullable=False),
    Column("revision_cycle", Integer, nullable=False),
    Column("status", String, nullable=False),                     # queued | sending | sent | failed
    Column("payload", JSONType, nullable=False),
    Column("send_attempts", Integer, nullable=False, default=0, server_default=text("0")),
    _ts("next_attempt_at"),
    Column("last_error", Text),
    Column("message_id", String),
    Column("provider_message_id", String),
    Column("thread_id", String),
    _ts("sent_at"),
    _ts("response_due_at"),
    Column("reminders_sent", Integer, nullable=False, default=0, server_default=text("0")),
    Column("follow_ups_sent", Integer, nullable=False, default=0, server_default=text("0")),
    # awaiting | received | complete | timeout | fallback_applied
    Column("response_status", String, nullable=False, default="awaiting", server_default=text("'awaiting'")),
    _ts("created_at", False, utcnow),
    _ts("updated_at", False, utcnow),
    UniqueConstraint("run_id", "revision_cycle", name="uq_brox_requests_run_cycle"),
)
Index("ix_brox_requests_status", brox_requests.c.status)
Index("ix_brox_requests_thread", brox_requests.c.thread_id)
Index("ix_brox_requests_message", brox_requests.c.message_id)

brox_responses = Table(
    "brox_responses", metadata,
    Column("response_id", String, primary_key=True),
    Column("workflow_ref_id", String, ForeignKey("brox_requests.workflow_ref_id"), nullable=False),
    Column("run_id", String, nullable=False),
    Column("provider_message_id", String, nullable=False, unique=True),
    Column("message_id", String),
    Column("thread_id", String),
    Column("sender", String, nullable=False),
    Column("subject", Text),
    _ts("received_at", False),
    Column("matched_by", String, nullable=False),
    Column("sender_verified", Boolean, nullable=False),
    Column("auth_results", JSONType),
    Column("body_path", String),
    Column("attachments", JSONType),
    Column("kind", String, nullable=False, default="reply", server_default=text("'reply'")),       # reply | late_reply
    Column("status", String, nullable=False, default="pending", server_default=text("'pending'")),   # pending | incomplete | processed
    _ts("created_at", False, utcnow),
)
Index("ix_brox_responses_ref", brox_responses.c.workflow_ref_id)

brox_email_events = Table(
    "brox_email_events", metadata,
    Column("id", BigId, primary_key=True, autoincrement=True),
    Column("workflow_ref_id", String),
    Column("run_id", String),
    Column("event", String, nullable=False),
    Column("message_id", String),
    Column("details", JSONType),          # metadata only: never email bodies or attachment content
    _ts("created_at", False, utcnow),
)
Index("ix_brox_email_events_ref", brox_email_events.c.workflow_ref_id)

brox_reports = Table(
    "brox_reports", metadata,
    Column("report_id", String, primary_key=True),
    Column("workflow_ref_id", String, ForeignKey("brox_requests.workflow_ref_id"), nullable=False),
    Column("run_id", String, nullable=False),
    Column("revision_cycle", Integer, nullable=False),
    Column("response_message_id", String),
    _ts("received_at"),
    Column("complete", Boolean, nullable=False),
    Column("body", JSONType, nullable=False),      # validated 05_brox_report
    Column("raw_body_path", String),
    Column("attachments", JSONType),
    _ts("created_at", False, utcnow),
)


def make_engine(url: str, echo: bool = False) -> Engine:
    """Create an engine. SQLite gets foreign-key enforcement so tests behave like Postgres."""
    engine = create_engine(url, echo=echo, future=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # pragma: no cover - trivial
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
    return engine


def create_all(engine: Engine) -> None:
    metadata.create_all(engine)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; treat them as UTC so they compare with aware ones."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
