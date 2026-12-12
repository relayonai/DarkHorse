"""Email gateway interface and the message types shared by every provider."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


class TransientSendError(Exception):
    """Temporary failure (network, rate limit, 5xx). The send may be retried."""


class PermanentSendError(Exception):
    """Failure that retrying will not fix (auth, invalid recipient, rejected message)."""


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes


@dataclass
class OutgoingEmail:
    sender: str
    to: list[str]
    subject: str
    text_body: str
    cc: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    attachments: list[Attachment] = field(default_factory=list)
    message_id: str | None = None          # our generated Message-ID (providers may rewrite it)
    thread_id: str | None = None           # provider thread to reply in
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)


@dataclass
class SentReceipt:
    provider_message_id: str
    thread_id: str | None
    message_id: str | None                 # the Message-ID actually used, read back from the sent copy


@dataclass
class IncomingEmail:
    provider_message_id: str
    thread_id: str | None
    message_id: str | None
    in_reply_to: str | None
    references: list[str]
    sender: str                            # lowercased address
    subject: str
    received_at: datetime
    headers: dict[str, list[str]]          # lowercased header name -> values (top-most first)
    text_body: str
    content_type: str
    attachments: list[Attachment] = field(default_factory=list)
    labels: set[str] = field(default_factory=set)

    def header(self, name: str) -> str | None:
        values = self.headers.get(name.lower())
        return values[0] if values else None


class EmailGateway(Protocol):
    def send(self, email: OutgoingEmail) -> SentReceipt: ...

    def find_sent_by_ref(self, workflow_ref_id: str) -> SentReceipt | None:
        """Look in the Sent folder for a request carrying this reference ID (crash reconciliation)."""

    def list_candidates(self) -> list[str]:
        """Provider IDs of incoming messages not yet labelled by the monitor."""

    def fetch(self, provider_message_id: str) -> IncomingEmail: ...

    def add_label(self, provider_message_id: str, label: str) -> None: ...
