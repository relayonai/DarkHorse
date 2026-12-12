"""Inbox monitor: find Brox AI's reply, verify it, match it to its request, and ingest it.

Matching order: provider thread → In-Reply-To/References → reference ID in the subject → reference ID in
the body. Nothing moves a run forward except a verified, matched reply (event `brox_response_matched`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from .. import state
from ..config import BroxEmailConfig
from ..db import brox_requests, brox_responses, utcnow
from ..storage import BlobStore
from .attachments import AttachmentGate
from .gateway import EmailGateway, IncomingEmail
from .ids import find_refs

_AUTH = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)", re.I)
_AUTO_SUBJECT = re.compile(r"^\s*(automatic reply|auto(matic)?[- ]?reply|out of (the )?office|autoreply)\b", re.I)
_BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@")
OPEN_STATUSES = ("awaiting", "received", "timeout")    # a reply here is processed normally
CLOSED_STATUSES = ("complete", "fallback_applied")       # a reply here is a late reply


@dataclass
class MonitorResult:
    provider_message_id: str
    outcome: str      # matched | late_reply | unmatched | unverified | auto_reply | bounce | duplicate
    workflow_ref_id: str | None = None
    response_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def parse_auth_results(msg: IncomingEmail) -> dict[str, str]:
    """Results from the top-most Authentication-Results header (added by our own receiving server)."""
    header = msg.header("authentication-results") or ""
    found: dict[str, str] = {}
    for mech, result in _AUTH.findall(header):
        found.setdefault(mech.lower(), result.lower())
    return found


def sender_allowed(sender: str, cfg: BroxEmailConfig) -> bool:
    if sender in cfg.allowed_reply_senders:
        return True
    domain = sender.rpartition("@")[2]
    return any(domain == d or domain.endswith("." + d) for d in cfg.allowed_reply_domains)


def auth_passes(auth: dict[str, str]) -> bool:
    return auth.get("dmarc") == "pass" or (auth.get("spf") == "pass" and auth.get("dkim") == "pass")


def is_auto_reply(msg: IncomingEmail) -> bool:
    auto = (msg.header("auto-submitted") or "no").strip().lower()
    if auto != "no":
        return True
    if msg.header("x-autoreply") or msg.header("x-autorespond"):
        return True
    if (msg.header("precedence") or "").strip().lower() in ("auto_reply", "bulk", "junk"):
        return True
    return bool(_AUTO_SUBJECT.match(msg.subject))


def is_bounce(msg: IncomingEmail) -> bool:
    return msg.sender.startswith(_BOUNCE_SENDERS) or msg.content_type == "multipart/report"


class InboxMonitor:
    def __init__(self, engine: Engine, gateway: EmailGateway, blobs: BlobStore, cfg: BroxEmailConfig,
                 gate: AttachmentGate, now=utcnow,
                 on_matched: Callable[[str, str], None] | None = None,
                 on_late_reply: Callable[[str, str], None] | None = None):
        self.engine, self.gateway, self.blobs, self.cfg, self.gate, self.now = engine, gateway, blobs, cfg, gate, now
        self.on_matched = on_matched or (lambda ref, rid: None)
        self.on_late_reply = on_late_reply or (lambda ref, rid: None)

    def poll_once(self) -> list[MonitorResult]:
        return [self.process(self.gateway.fetch(pid)) for pid in self.gateway.list_candidates()]

    # --- matching -----------------------------------------------------------------------------
    def _request_by(self, column, value) -> dict[str, Any] | None:
        if not value:
            return None
        with self.engine.connect() as conn:
            row = conn.execute(select(brox_requests).where(column == value)
                               .where(brox_requests.c.status.in_(("sent", "failed")))).mappings().first()
        return dict(row) if row else None

    def match(self, msg: IncomingEmail) -> tuple[dict[str, Any] | None, str | None]:
        req = self._request_by(brox_requests.c.thread_id, msg.thread_id)
        if req:
            return req, "thread"
        for mid in ([msg.in_reply_to] if msg.in_reply_to else []) + list(reversed(msg.references)):
            req = self._request_by(brox_requests.c.message_id, mid)
            if req:
                return req, "in_reply_to"
        for ref in find_refs(msg.subject):
            req = self._request_by(brox_requests.c.workflow_ref_id, ref)
            if req:
                return req, "reference_id_subject"
        for ref in find_refs(msg.text_body):
            req = self._request_by(brox_requests.c.workflow_ref_id, ref)
            if req:
                return req, "reference_id_body"
        return None, None

    # --- processing ---------------------------------------------------------------------------
    def process(self, msg: IncomingEmail) -> MonitorResult:
        pid = msg.provider_message_id
        labels = self.cfg.labels

        with self.engine.connect() as conn:
            seen = conn.execute(select(brox_responses.c.response_id)
                                .where(brox_responses.c.provider_message_id == pid)).scalar_one_or_none()
        if seen:
            self.gateway.add_label(pid, labels.matched)
            return MonitorResult(pid, "duplicate", response_id=seen)

        if is_bounce(msg):
            return self._handle_bounce(msg)

        auth = parse_auth_results(msg)
        allowed = sender_allowed(msg.sender, self.cfg)
        verified = allowed and (auth_passes(auth) or not self.cfg.require_sender_auth_pass)
        if not verified:
            self.gateway.add_label(pid, labels.quarantine if allowed else labels.ignored)
            state.log_event(self.engine, "unverified_sender_ignored", message_id=msg.message_id, now=self.now,
                            provider_message_id=pid, sender_allowed=allowed, auth=auth)
            return MonitorResult(pid, "unverified", details={"sender_allowed": allowed, "auth": auth})

        req, matched_by = self.match(msg)
        if is_auto_reply(msg):
            self.gateway.add_label(pid, labels.ignored)
            state.log_event(self.engine, "auto_reply_ignored", req and req["workflow_ref_id"],
                            req and req["run_id"], msg.message_id, now=self.now, provider_message_id=pid)
            return MonitorResult(pid, "auto_reply", req and req["workflow_ref_id"])

        if req is None:
            self.blobs.put(f"quarantine/{pid}/body.txt", msg.text_body.encode(), "text/plain")
            self.gateway.add_label(pid, labels.quarantine)
            state.log_event(self.engine, "reply_unmatched", message_id=msg.message_id, now=self.now,
                            provider_message_id=pid, sender=msg.sender, alert=True)
            return MonitorResult(pid, "unmatched")

        late = req["response_status"] in CLOSED_STATUSES
        response_id, details = self._ingest(msg, req, matched_by, auth, late)
        ref, run_id = req["workflow_ref_id"], req["run_id"]
        if late:
            self.gateway.add_label(pid, labels.processed)
            state.log_event(self.engine, "late_reply", ref, run_id, msg.message_id, now=self.now,
                            matched_by=matched_by, policy=self.cfg.late_reply_policy, **details)
            self.on_late_reply(ref, response_id)
            return MonitorResult(pid, "late_reply", ref, response_id, details)

        with self.engine.begin() as conn:
            conn.execute(update(brox_requests).where(brox_requests.c.workflow_ref_id == ref)
                         .values(response_status="received", updated_at=self.now()))
        self.gateway.add_label(pid, labels.matched)
        state.set_run_state(self.engine, run_id, state.RESPONSE_RECEIVED, now=self.now)
        state.log_event(self.engine, "reply_matched", ref, run_id, msg.message_id, now=self.now,
                        matched_by=matched_by, **details)
        self.on_matched(ref, response_id)            # orchestrator: start Agent 05 Phase B
        return MonitorResult(pid, "matched", ref, response_id, details)

    def _ingest(self, msg: IncomingEmail, req: dict[str, Any], matched_by: str, auth: dict[str, str],
                late: bool) -> tuple[str, dict[str, Any]]:
        ref, run_id = req["workflow_ref_id"], req["run_id"]
        pid = msg.provider_message_id
        base = f"runs/{run_id}/brox/{ref}/{pid}"
        body_path = self.blobs.put(f"{base}/body.txt", msg.text_body.encode(), "text/plain")
        records = []
        for att in msg.attachments:
            result = self.gate.process(att, base)
            if result.text:
                result.record["text_path"] = self.blobs.put(
                    f"{base}/text/{result.record['sha256'][:12]}.txt", result.text.encode(), "text/plain")
            records.append(result.record)
        response_id = f"resp_{pid}"
        with self.engine.begin() as conn:
            conn.execute(insert(brox_responses).values(
                response_id=response_id, workflow_ref_id=ref, run_id=run_id, provider_message_id=pid,
                message_id=msg.message_id, thread_id=msg.thread_id, sender=msg.sender, subject=msg.subject,
                received_at=msg.received_at, matched_by=matched_by, sender_verified=True, auth_results=auth,
                body_path=body_path, attachments=records, kind="late_reply" if late else "reply",
                status="pending", created_at=self.now()))
        rejected = [r["rejection_reason"] for r in records if not r["accepted"]]
        details = {"attachments": len(records), "accepted": len(records) - len(rejected)}
        if rejected:
            details["rejected"] = rejected
        return response_id, details

    def _handle_bounce(self, msg: IncomingEmail) -> MonitorResult:
        pid = msg.provider_message_id
        req, matched_by = self.match(msg)
        self.gateway.add_label(pid, self.cfg.labels.processed if req else self.cfg.labels.quarantine)
        if not req or req["status"] != "sent" or req["response_status"] not in ("awaiting", "timeout"):
            state.log_event(self.engine, "bounce_unmatched", message_id=msg.message_id, now=self.now,
                            provider_message_id=pid)
            return MonitorResult(pid, "bounce")
        ref, run_id = req["workflow_ref_id"], req["run_id"]
        with self.engine.begin() as conn:
            conn.execute(update(brox_requests).where(brox_requests.c.workflow_ref_id == ref)
                         .values(status="failed", last_error="bounced", updated_at=self.now()))
        state.set_run_state(self.engine, run_id, state.EMAIL_SEND_FAILED, now=self.now)
        state.log_event(self.engine, "bounce", ref, run_id, msg.message_id, now=self.now,
                        matched_by=matched_by, policy=self.cfg.on_send_failure, alert=True)
        return MonitorResult(pid, "bounce", ref)
