"""Request outbox: at most one request email per run and revision cycle.

- `enqueue` stores a validated request as `queued`. The workflow reference ID is the primary key, so a
  duplicate is rejected by the database itself.
- `deliver_due` claims queued rows with a conditional UPDATE (status queued -> sending). Only one worker
  can win the claim, on Postgres and SQLite alike.
- `reconcile_stale` handles a crash between "sent" and "recorded": before re-sending, it looks for the
  request in the Sent folder, and if it's there, records it instead of sending again.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, insert, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from .. import state
from ..config import BroxEmailConfig
from ..contracts import validate
from ..db import brox_requests, utcnow
from ..storage import BlobStore
from .gateway import EmailGateway, PermanentSendError, SentReceipt, TransientSendError
from .render import build_request_email


class DuplicateRequestError(Exception):
    def __init__(self, workflow_ref_id: str, status: str):
        self.workflow_ref_id, self.status = workflow_ref_id, status
        super().__init__(f"request {workflow_ref_id} already exists (status {status})")


class RequestRejected(ValueError):
    """The payload is valid JSON Schema but breaks an integrity rule."""


@dataclass
class DeliveryResult:
    workflow_ref_id: str
    status: str                   # sent | retry_scheduled | failed | reconciled_sent | requeued
    detail: str | None = None


def _check_integrity(payload: dict[str, Any], cfg: BroxEmailConfig) -> None:
    ref = payload["workflow_ref_id"]
    email = payload["email"]
    if email["idempotency_key"] != ref:
        raise RequestRejected("idempotency_key must equal workflow_ref_id")
    if not email["subject"].startswith(f"[{ref}]"):
        raise RequestRejected("subject must start with [workflow_ref_id]")
    if email["to"].lower() != cfg.to.lower():
        raise RequestRejected(f"recipient must be the configured Brox AI address ({cfg.to})")
    if not ref.endswith(f"-C{payload['revision_cycle']}"):
        raise RequestRejected("workflow_ref_id cycle suffix must match revision_cycle")
    labels = [v["label"] for v in payload["variations"]]
    if sorted(labels) != ["Variation A", "Variation B", "Variation C"]:
        raise RequestRejected("variations must be labelled exactly Variation A, B and C")
    if len({v["variant_id"] for v in payload["variations"]}) != 3:
        raise RequestRejected("the three variations must be different variants")
    if not payload["consolidation"]["must_include_preserved"]:
        raise RequestRejected("consolidation must preserve every must_include fact")


class BroxOutbox:
    def __init__(self, engine: Engine, gateway: EmailGateway, blobs: BlobStore, cfg: BroxEmailConfig,
                 now=utcnow):
        self.engine, self.gateway, self.blobs, self.cfg, self.now = engine, gateway, blobs, cfg, now

    # --- queries ------------------------------------------------------------------------------
    def get(self, workflow_ref_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(brox_requests).where(
                brox_requests.c.workflow_ref_id == workflow_ref_id)).mappings().first()
        return dict(row) if row else None

    def status(self, run_id: str, revision_cycle: int) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(brox_requests).where(and_(
                brox_requests.c.run_id == run_id, brox_requests.c.revision_cycle == revision_cycle))).mappings().first()
        if not row:
            return None
        return {k: row[k] for k in ("workflow_ref_id", "status", "send_attempts", "sent_at",
                                    "response_status", "response_due_at", "last_error")}

    # --- enqueue ------------------------------------------------------------------------------
    def enqueue(self, payload: dict[str, Any]) -> dict[str, Any]:
        validate("05_brox_request", payload)
        _check_integrity(payload, self.cfg)
        ref, run_id, cycle = payload["workflow_ref_id"], payload["run_id"], payload["revision_cycle"]
        state.set_run_state(self.engine, run_id, state.EMAIL_QUEUED, game_id=payload["game_id"],
                            revision_cycle=cycle, now=self.now)
        ts = self.now()
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(brox_requests).values(
                    workflow_ref_id=ref, run_id=run_id, revision_cycle=cycle, status="queued",
                    payload=payload, next_attempt_at=ts, created_at=ts, updated_at=ts))
        except IntegrityError:
            existing = self.get(ref) or self._by_run_cycle(run_id, cycle)
            status = existing["status"] if existing else "unknown"
            state.log_event(self.engine, "duplicate_request_blocked", ref, run_id, now=self.now,
                            existing_status=status)
            raise DuplicateRequestError(ref, status) from None
        state.log_event(self.engine, "request_queued", ref, run_id, now=self.now)
        return {"workflow_ref_id": ref, "status": "queued"}

    def _by_run_cycle(self, run_id: str, cycle: int) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(brox_requests).where(and_(
                brox_requests.c.run_id == run_id, brox_requests.c.revision_cycle == cycle))).mappings().first()
        return dict(row) if row else None

    # --- delivery -----------------------------------------------------------------------------
    def deliver_due(self, limit: int = 10) -> list[DeliveryResult]:
        results = self.reconcile_stale()
        now = self.now()
        with self.engine.connect() as conn:
            refs = conn.execute(select(brox_requests.c.workflow_ref_id).where(and_(
                brox_requests.c.status == "queued",
                or_(brox_requests.c.next_attempt_at.is_(None), brox_requests.c.next_attempt_at <= now),
            )).order_by(brox_requests.c.created_at).limit(limit)).scalars().all()
        for ref in refs:
            res = self.deliver_one(ref)
            if res:
                results.append(res)
        return results

    def _claim(self, ref: str) -> bool:
        with self.engine.begin() as conn:
            res = conn.execute(update(brox_requests)
                               .where(and_(brox_requests.c.workflow_ref_id == ref, brox_requests.c.status == "queued"))
                               .values(status="sending", send_attempts=brox_requests.c.send_attempts + 1,
                                       updated_at=self.now()))
        return res.rowcount == 1

    def deliver_one(self, ref: str) -> DeliveryResult | None:
        if not self._claim(ref):
            return None                                   # another worker has it, or it's not queued
        row = self.get(ref)
        run_id, attempt = row["run_id"], row["send_attempts"]
        state.set_run_state(self.engine, run_id, state.EMAIL_SENDING, now=self.now)
        state.log_event(self.engine, "send_attempt", ref, run_id, now=self.now, attempt=attempt)
        try:
            email = build_request_email(row["payload"], self.cfg, self.blobs)
            receipt = self.gateway.send(email)
        except TransientSendError as exc:
            return self._after_failure(row, str(exc), permanent=False)
        except PermanentSendError as exc:
            return self._after_failure(row, str(exc), permanent=True)
        except Exception as exc:  # noqa: BLE001 - rendering/storage errors: treat as permanent, alert
            return self._after_failure(row, f"{type(exc).__name__}: {exc}", permanent=True)
        self._mark_sent(row, receipt, generated_message_id=email.message_id)
        return DeliveryResult(ref, "sent")

    def _mark_sent(self, row: dict[str, Any], receipt: SentReceipt, generated_message_id: str | None,
                   event: str = "sent") -> None:
        ts = self.now()
        with self.engine.begin() as conn:
            conn.execute(update(brox_requests).where(brox_requests.c.workflow_ref_id == row["workflow_ref_id"])
                         .values(status="sent", message_id=receipt.message_id or generated_message_id,
                                 provider_message_id=receipt.provider_message_id, thread_id=receipt.thread_id,
                                 sent_at=ts, response_due_at=ts + self.cfg.response_timeout,
                                 last_error=None, updated_at=ts))
        state.set_run_state(self.engine, row["run_id"], state.AWAITING_BROX_RESPONSE, now=self.now)
        state.log_event(self.engine, event, row["workflow_ref_id"], row["run_id"],
                        message_id=receipt.message_id, now=self.now, thread_id=receipt.thread_id)

    def _after_failure(self, row: dict[str, Any], error: str, permanent: bool) -> DeliveryResult:
        ref, run_id, attempt = row["workflow_ref_id"], row["run_id"], row["send_attempts"]
        give_up = permanent or attempt >= self.cfg.send_retry.max_attempts
        ts = self.now()
        values: dict[str, Any] = {"last_error": error[:500], "updated_at": ts}
        if give_up:
            values["status"] = "failed"
        else:
            values.update(status="queued", next_attempt_at=ts + self.cfg.send_retry.delay_after(attempt))
        with self.engine.begin() as conn:
            conn.execute(update(brox_requests).where(brox_requests.c.workflow_ref_id == ref).values(**values))
        if give_up:
            state.set_run_state(self.engine, run_id, state.EMAIL_SEND_FAILED, now=self.now)
            state.log_event(self.engine, "send_failed", ref, run_id, now=self.now, attempt=attempt,
                            permanent=permanent, error=error[:200], policy=self.cfg.on_send_failure)
            return DeliveryResult(ref, "failed", error)
        state.set_run_state(self.engine, run_id, state.EMAIL_QUEUED, now=self.now)
        state.log_event(self.engine, "send_retry_scheduled", ref, run_id, now=self.now, attempt=attempt,
                        next_attempt_at=values["next_attempt_at"], error=error[:200])
        return DeliveryResult(ref, "retry_scheduled", error)

    def reconcile_stale(self) -> list[DeliveryResult]:
        """Recover rows stuck in `sending` (worker crashed mid-send) without ever sending twice."""
        cutoff = self.now() - self.cfg.stale_sending_after
        with self.engine.connect() as conn:
            rows = conn.execute(select(brox_requests).where(and_(
                brox_requests.c.status == "sending", brox_requests.c.updated_at < cutoff))).mappings().all()
        results = []
        for row in map(dict, rows):
            receipt = self.gateway.find_sent_by_ref(row["workflow_ref_id"])
            if receipt:
                self._mark_sent(row, receipt, generated_message_id=None, event="reconciled_sent")
                results.append(DeliveryResult(row["workflow_ref_id"], "reconciled_sent"))
                continue
            with self.engine.begin() as conn:
                conn.execute(update(brox_requests)
                             .where(and_(brox_requests.c.workflow_ref_id == row["workflow_ref_id"],
                                         brox_requests.c.status == "sending"))
                             .values(status="queued", next_attempt_at=self.now(), updated_at=self.now()))
            state.log_event(self.engine, "stale_send_requeued", row["workflow_ref_id"], row["run_id"], now=self.now)
            results.append(DeliveryResult(row["workflow_ref_id"], "requeued"))
        return results
