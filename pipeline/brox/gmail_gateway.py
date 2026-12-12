"""Gmail API gateway (recommended provider).

Requires the `gmail` extra: google-api-python-client, google-auth, google-auth-oauthlib.
Authorize once with `scripts/gmail_authorize.py`, then keep the token file in the secret store.
Scopes: gmail.send + gmail.modify (read, label). Push notifications (users.watch → Pub/Sub) are a
Phase 2 addition; this gateway supports polling, which the inbox monitor uses as its safety sweep.
"""
from __future__ import annotations

import base64
import socket
from typing import Any

from .gateway import IncomingEmail, OutgoingEmail, PermanentSendError, SentReceipt, TransientSendError
from .ids import find_refs
from .mime import build_mime, parse_raw_email

SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.modify"]
_TRANSIENT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError", "internalError"}


def build_service(token_file: str):
    """Build an authorized Gmail service from a stored OAuth token file."""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(token_file, SCOPES)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _classify(exc: Exception) -> Exception:
    """Map Google client errors to Transient/Permanent send errors."""
    from googleapiclient.errors import HttpError

    if isinstance(exc, HttpError):
        status = int(getattr(exc.resp, "status", 0) or 0)
        reasons = {d.get("reason") for d in (getattr(exc, "error_details", None) or []) if isinstance(d, dict)}
        if status == 429 or status >= 500 or (status == 403 and reasons & _TRANSIENT_REASONS):
            return TransientSendError(f"gmail http {status}")
        return PermanentSendError(f"gmail http {status}")
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError, OSError)):
        return TransientSendError(type(exc).__name__)
    return PermanentSendError(type(exc).__name__)


class GmailGateway:
    def __init__(self, service: Any, query: str, monitor_labels: tuple[str, ...], user_id: str = "me",
                 max_pages: int = 5):
        """`query` pre-filters candidates, e.g. 'from:(brox.ai OR mailer-daemon) newer_than:7d'.
        Messages carrying any of `monitor_labels` are skipped (already handled)."""
        self.svc = service
        self.monitor_labels = tuple(monitor_labels)
        self.user = user_id
        self.query = query
        self.max_pages = max_pages
        self._label_ids: dict[str, str] = {}

    # --- send ---------------------------------------------------------------------------------
    def send(self, email: OutgoingEmail) -> SentReceipt:
        raw = base64.urlsafe_b64encode(build_mime(email).as_bytes()).decode()
        body: dict[str, Any] = {"raw": raw}
        if email.thread_id:
            body["threadId"] = email.thread_id
        try:
            res = self.svc.users().messages().send(userId=self.user, body=body).execute()
        except Exception as exc:  # noqa: BLE001 - classified below
            raise _classify(exc) from exc
        return SentReceipt(res["id"], res.get("threadId"), self._message_id_header(res["id"]) or email.message_id)

    def _message_id_header(self, pid: str) -> str | None:
        try:
            meta = self.svc.users().messages().get(userId=self.user, id=pid, format="metadata",
                                                    metadataHeaders=["Message-ID"]).execute()
        except Exception:  # noqa: BLE001 - best effort; the stored generated ID is the fallback
            return None
        for h in meta.get("payload", {}).get("headers", []):
            if h.get("name", "").lower() == "message-id":
                return h.get("value")
        return None

    def find_sent_by_ref(self, workflow_ref_id: str) -> SentReceipt | None:
        res = self.svc.users().messages().list(
            userId=self.user, q=f'in:sent subject:"[{workflow_ref_id}]"', maxResults=10).execute()
        for item in res.get("messages", []):
            meta = self.svc.users().messages().get(userId=self.user, id=item["id"], format="metadata",
                                                    metadataHeaders=["Subject", "Message-ID", "In-Reply-To"]).execute()
            headers = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
            if workflow_ref_id in find_refs(headers.get("subject")) and not headers.get("in-reply-to"):
                return SentReceipt(item["id"], meta.get("threadId"), headers.get("message-id"))
        return None

    # --- receive ------------------------------------------------------------------------------
    def list_candidates(self) -> list[str]:
        ours = {self._label_id(name, create=False) for name in self.monitor_labels} - {None}
        ids: list[str] = []
        token = None
        for _ in range(self.max_pages):
            res = self.svc.users().messages().list(userId=self.user, q=self.query, pageToken=token,
                                                   maxResults=100).execute()
            for item in res.get("messages", []):
                meta = self.svc.users().messages().get(userId=self.user, id=item["id"], format="minimal").execute()
                if "SENT" in meta.get("labelIds", []) or ours & set(meta.get("labelIds", [])):
                    continue
                ids.append(item["id"])
            token = res.get("nextPageToken")
            if not token:
                break
        return ids

    def fetch(self, provider_message_id: str) -> IncomingEmail:
        res = self.svc.users().messages().get(userId=self.user, id=provider_message_id, format="raw").execute()
        raw = base64.urlsafe_b64decode(res["raw"].encode())
        names = {v: k for k, v in self._label_ids.items()}
        labels = {names.get(lid, lid) for lid in res.get("labelIds", [])}
        return parse_raw_email(raw, provider_message_id, res.get("threadId"), labels)

    def add_label(self, provider_message_id: str, label: str) -> None:
        lid = self._label_id(label, create=True)
        self.svc.users().messages().modify(userId=self.user, id=provider_message_id,
                                           body={"addLabelIds": [lid]}).execute()

    # --- labels -------------------------------------------------------------------------------
    def _label_id(self, name: str, create: bool) -> str | None:
        if name in self._label_ids:
            return self._label_ids[name]
        for lab in self.svc.users().labels().list(userId=self.user).execute().get("labels", []):
            self._label_ids[lab["name"]] = lab["id"]
        if name not in self._label_ids and create:
            lab = self.svc.users().labels().create(userId=self.user, body={
                "name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}).execute()
            self._label_ids[name] = lab["id"]
        return self._label_ids.get(name)
