"""Typed configuration loaded from config/*.yaml."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

_DURATION = re.compile(r"^\s*(\d+)\s*([smhd])\s*$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def parse_duration(value: str | int | float) -> timedelta:
    """'90s' / '15m' / '6h' / '7d' -> timedelta. Bare numbers are seconds."""
    if isinstance(value, (int, float)):
        return timedelta(seconds=value)
    m = _DURATION.match(str(value))
    if not m:
        raise ValueError(f"invalid duration: {value!r}")
    return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    backoff_seconds: tuple[int, ...] = (60, 300, 900, 1800, 3600)

    def delay_after(self, attempt: int) -> timedelta:
        """Delay before the next try, after `attempt` failed attempts (1-based)."""
        idx = min(max(attempt - 1, 0), len(self.backoff_seconds) - 1)
        return timedelta(seconds=self.backoff_seconds[idx])


@dataclass(frozen=True)
class Labels:
    matched: str = "DH/Brox/Matched"
    processed: str = "DH/Brox/Processed"
    quarantine: str = "DH/Brox/Quarantine"
    ignored: str = "DH/Brox/Ignored"

    def all(self) -> tuple[str, ...]:
        return (self.matched, self.processed, self.quarantine, self.ignored)


DEFAULT_ALLOWED_MIME = (
    "application/pdf", "text/csv", "application/json", "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "image/png", "image/jpeg",
)


@dataclass(frozen=True)
class BroxEmailConfig:
    sender: str
    to: str
    provider: str = "gmail_api"
    cc: tuple[str, ...] = ()
    custom_header: str = "X-DarkHorse-Workflow-ID"
    message_id_domain: str = "darkhorse.agency"
    # outgoing
    attach_format: str = "jpg"
    jpeg_quality: int = 90
    include_scores_template_csv: bool = True
    max_total_attachment_mb: float = 20
    signed_link_ttl: timedelta = timedelta(days=7)
    send_retry: RetryPolicy = field(default_factory=RetryPolicy)
    stale_sending_after: timedelta = timedelta(minutes=5)
    # incoming
    labels: Labels = field(default_factory=Labels)
    allowed_reply_senders: tuple[str, ...] = ()
    allowed_reply_domains: tuple[str, ...] = ()
    require_sender_auth_pass: bool = True
    incoming_allowed_mime: tuple[str, ...] = DEFAULT_ALLOWED_MIME
    incoming_max_file_mb: float = 25
    malware_scan: bool = True
    # timing
    reminder_after: timedelta = timedelta(hours=6)
    max_reminders: int = 1
    response_timeout: timedelta = timedelta(hours=24)
    on_timeout: str = "hold"          # hold | fallback
    on_send_failure: str = "hold"     # hold | fallback
    max_follow_ups: int = 2
    late_reply_policy: str = "attach"
    retention_days: int = 365

    def __post_init__(self):
        if self.on_timeout not in ("hold", "fallback"):
            raise ValueError("on_timeout must be 'hold' or 'fallback'")
        if self.on_send_failure not in ("hold", "fallback"):
            raise ValueError("on_send_failure must be 'hold' or 'fallback'")


@dataclass(frozen=True)
class BroxConfig:
    channel: str
    email: BroxEmailConfig


def _email_from_dict(d: dict[str, Any]) -> BroxEmailConfig:
    att = d.get("attachments", {}) or {}
    inc = d.get("incoming_attachments", {}) or {}
    mon = d.get("monitor", {}) or {}
    retry = d.get("send_retry", {}) or {}
    labels = mon.get("processing_labels", {}) or {}
    return BroxEmailConfig(
        provider=d.get("provider", "gmail_api"),
        sender=d["from"],
        to=d["to"],
        cc=tuple(d.get("cc") or ()),
        custom_header=d.get("custom_header", "X-DarkHorse-Workflow-ID"),
        message_id_domain=d.get("message_id_domain", "darkhorse.agency"),
        attach_format=att.get("format", "jpg"),
        jpeg_quality=int(att.get("jpeg_quality", 90)),
        include_scores_template_csv=bool(att.get("include_scores_template_csv", True)),
        max_total_attachment_mb=float(att.get("max_total_mb", 20)),
        signed_link_ttl=parse_duration(d.get("signed_link_ttl", "7d")),
        send_retry=RetryPolicy(
            max_attempts=int(retry.get("max_attempts", 5)),
            backoff_seconds=tuple(retry.get("backoff_seconds", (60, 300, 900, 1800, 3600))),
        ),
        labels=Labels(
            matched=labels.get("matched", "DH/Brox/Matched"),
            processed=labels.get("processed", "DH/Brox/Processed"),
            quarantine=labels.get("quarantine", "DH/Brox/Quarantine"),
            ignored=labels.get("ignored", "DH/Brox/Ignored"),
        ),
        allowed_reply_senders=tuple(s.lower() for s in d.get("allowed_reply_senders") or ()),
        allowed_reply_domains=tuple(s.lower() for s in d.get("allowed_reply_domains") or ()),
        require_sender_auth_pass=bool(d.get("require_sender_auth_pass", True)),
        incoming_allowed_mime=tuple(inc.get("allowed_mime") or DEFAULT_ALLOWED_MIME),
        incoming_max_file_mb=float(inc.get("max_file_mb", 25)),
        malware_scan=bool(inc.get("malware_scan", True)),
        reminder_after=parse_duration(d.get("reminder_after", "6h")),
        max_reminders=int(d.get("max_reminders", 1)),
        response_timeout=parse_duration(d.get("response_timeout", "24h")),
        on_timeout=d.get("on_timeout", "hold"),
        on_send_failure=d.get("on_send_failure", "hold"),
        max_follow_ups=int(d.get("max_follow_ups", 2)),
        late_reply_policy=d.get("late_reply_policy", "attach"),
        retention_days=int(d.get("retention_days", 365)),
    )


def load_brox_config(path: str | Path) -> BroxConfig:
    raw = yaml.safe_load(Path(path).read_text())
    return BroxConfig(channel=raw.get("channel", "email"), email=_email_from_dict(raw["email"]))
