"""In-memory email gateway for tests, local development and offline smoke tests.

It goes through the same MIME build/parse path as real providers, so headers, threading and
attachments behave realistically.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .gateway import Attachment, IncomingEmail, OutgoingEmail, SentReceipt
from .ids import find_refs
from .mime import build_mime, parse_raw_email


@dataclass
class _Stored:
    raw: bytes
    thread_id: str
    folder: str                      # "sent" | "inbox"
    labels: set[str] = field(default_factory=set)


class FakeGateway:
    def __init__(self, rewrite_message_ids: bool = False):
        self._ids = itertools.count(1)
        self.messages: dict[str, _Stored] = {}
        self.send_failures: list[Exception] = []     # raised by the next send() calls, in order
        self.rewrite_message_ids = rewrite_message_ids
        self.sent_log: list[EmailMessage] = []

    # --- EmailGateway ------------------------------------------------------------------------
    def send(self, email: OutgoingEmail) -> SentReceipt:
        if self.send_failures:
            raise self.send_failures.pop(0)
        msg = build_mime(email)
        if self.rewrite_message_ids:      # simulate providers that replace our Message-ID
            del msg["Message-ID"]
            msg["Message-ID"] = make_msgid(domain="provider.example")
        pid = f"m{next(self._ids)}"
        thread = email.thread_id or f"t-{pid}"
        self.messages[pid] = _Stored(msg.as_bytes(), thread, "sent")
        self.sent_log.append(msg)
        return SentReceipt(provider_message_id=pid, thread_id=thread, message_id=msg["Message-ID"])

    def find_sent_by_ref(self, workflow_ref_id: str) -> SentReceipt | None:
        for pid, st in self.messages.items():
            if st.folder != "sent":
                continue
            parsed = parse_raw_email(st.raw, pid, st.thread_id)
            if workflow_ref_id in find_refs(parsed.subject) and not parsed.in_reply_to:
                return SentReceipt(pid, st.thread_id, parsed.message_id)
        return None

    def list_candidates(self) -> list[str]:
        return [pid for pid, st in self.messages.items() if st.folder == "inbox" and not st.labels]

    def fetch(self, provider_message_id: str) -> IncomingEmail:
        st = self.messages[provider_message_id]
        return parse_raw_email(st.raw, provider_message_id, st.thread_id, st.labels)

    def add_label(self, provider_message_id: str, label: str) -> None:
        self.messages[provider_message_id].labels.add(label)

    # --- test helpers ------------------------------------------------------------------------
    def deliver(self, *, sender: str, subject: str, body: str, thread_id: str | None = None,
                in_reply_to: str | None = None, attachments: list[Attachment] | None = None,
                auth_results: str | None = "mx.example; spf=pass; dkim=pass; dmarc=pass",
                extra_headers: dict[str, str] | None = None) -> str:
        """Put a message in the inbox and return its provider ID."""
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = "ops@darkhorse.example"
        msg["Subject"] = subject
        msg["Date"] = formatdate(usegmt=True)
        msg["Message-ID"] = make_msgid(domain="sender.example")
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        if auth_results:
            msg["Authentication-Results"] = auth_results
        for k, v in (extra_headers or {}).items():
            msg[k] = v
        msg.set_content(body)
        for att in attachments or []:
            mt, _, st = att.content_type.partition("/")
            msg.add_attachment(att.data, maintype=mt, subtype=st, filename=att.filename)
        pid = f"m{next(self._ids)}"
        self.messages[pid] = _Stored(msg.as_bytes(), thread_id or f"t-{pid}", "inbox")
        return pid

    def last_sent(self) -> EmailMessage:
        return self.sent_log[-1]


class FileFakeGateway(FakeGateway):
    """FakeGateway saved to a JSON file after every change, so a run parked between processes (HubRunner)
    keeps its threads. Still sends nothing anywhere."""

    def __init__(self, path, rewrite_message_ids: bool = False):
        import base64
        import json
        from pathlib import Path

        super().__init__(rewrite_message_ids)
        self.path = Path(path)
        if self.path.exists():
            d = json.loads(self.path.read_text())
            self._ids = itertools.count(d["next_id"])
            self.messages = {pid: _Stored(base64.b64decode(m["raw"]), m["thread_id"], m["folder"], set(m["labels"]))
                             for pid, m in d["messages"].items()}

    def _save(self) -> None:
        import base64
        import json

        nxt = next(self._ids)
        self._ids = itertools.count(nxt)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"next_id": nxt, "messages": {
            pid: {"raw": base64.b64encode(st.raw).decode(), "thread_id": st.thread_id, "folder": st.folder,
                  "labels": sorted(st.labels)} for pid, st in self.messages.items()}}))

    def send(self, email):
        receipt = super().send(email)
        self._save()
        return receipt

    def add_label(self, provider_message_id, label):
        super().add_label(provider_message_id, label)
        self._save()

    def deliver(self, **kw):
        pid = super().deliver(**kw)
        self._save()
        return pid

    def last_sent_raw(self) -> bytes | None:
        sent = [st for st in self.messages.values() if st.folder == "sent"]
        return sent[-1].raw if sent else None
