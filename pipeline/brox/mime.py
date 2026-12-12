"""Build outgoing RFC 5322 messages and parse incoming raw messages."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, getaddresses, make_msgid, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

from .gateway import Attachment, IncomingEmail, OutgoingEmail


def new_message_id(workflow_ref_id: str, domain: str) -> str:
    return make_msgid(idstring=workflow_ref_id, domain=domain)


def build_mime(email: OutgoingEmail) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = email.sender
    msg["To"] = ", ".join(email.to)
    if email.cc:
        msg["Cc"] = ", ".join(email.cc)
    msg["Subject"] = email.subject
    msg["Date"] = formatdate(usegmt=True)
    if email.message_id:
        msg["Message-ID"] = email.message_id
    if email.in_reply_to:
        msg["In-Reply-To"] = email.in_reply_to
    refs = list(email.references)
    if email.in_reply_to and email.in_reply_to not in refs:
        refs.append(email.in_reply_to)
    if refs:
        msg["References"] = " ".join(refs)
    for name, value in email.headers.items():
        msg[name] = value
    msg.set_content(email.text_body)
    for att in email.attachments:
        maintype, _, subtype = att.content_type.partition("/")
        msg.add_attachment(att.data, maintype=maintype or "application",
                           subtype=subtype or "octet-stream", filename=att.filename)
    return msg


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    p = _TextExtractor()
    p.feed(markup)
    text = html.unescape("".join(p.parts))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_QUOTE_HEADER = re.compile(r"^\s*On .{3,200} wrote:\s*$|^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.I)


def strip_quoted(text: str) -> str:
    """Drop the quoted original (lines after 'On … wrote:' and '>' lines) from a reply."""
    out = []
    for line in text.splitlines():
        if _QUOTE_HEADER.match(line):
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _ids(value: str | None) -> list[str]:
    return re.findall(r"<[^<>\s]+>", value or "")


def parse_raw_email(raw: bytes, provider_message_id: str, thread_id: str | None = None,
                    labels: set[str] | None = None) -> IncomingEmail:
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    headers: dict[str, list[str]] = {}
    for name, value in msg.items():
        headers.setdefault(name.lower(), []).append(str(value))

    body_part = msg.get_body(preferencelist=("plain",))
    if body_part is not None:
        text = body_part.get_content()
    else:
        html_part = msg.get_body(preferencelist=("html",))
        text = html_to_text(html_part.get_content()) if html_part is not None else ""

    attachments = []
    for part in msg.iter_attachments():
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        attachments.append(Attachment(filename=part.get_filename() or "unnamed",
                                      content_type=part.get_content_type(), data=payload))

    try:
        received = parsedate_to_datetime(msg["Date"]) if msg["Date"] else datetime.now(timezone.utc)
        if received.tzinfo is None:
            received = received.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        received = datetime.now(timezone.utc)

    in_reply_to = _ids(msg["In-Reply-To"])
    return IncomingEmail(
        provider_message_id=provider_message_id,
        thread_id=thread_id,
        message_id=(_ids(msg["Message-ID"]) or [None])[0],
        in_reply_to=in_reply_to[0] if in_reply_to else None,
        references=_ids(msg["References"]),
        sender=parseaddr(str(msg["From"] or ""))[1].lower(),
        subject=str(msg["Subject"] or ""),
        received_at=received,
        headers=headers,
        text_body=text or "",
        content_type=msg.get_content_type(),
        attachments=attachments,
        labels=set(labels or ()),
    )


def recipients(msg_headers: dict[str, list[str]]) -> list[str]:
    vals = msg_headers.get("to", []) + msg_headers.get("cc", [])
    return [addr.lower() for _, addr in getaddresses(vals)]
