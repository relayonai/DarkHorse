"""Turn a validated 05_brox_request payload into the outgoing email (body, attachments, headers)."""
from __future__ import annotations

import copy
import csv
import io
from pathlib import Path
from typing import Any

import jinja2
from PIL import Image

from ..config import BroxEmailConfig
from ..storage import BlobStore
from .gateway import Attachment, OutgoingEmail
from .mime import new_message_id

TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
_env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATE_DIR)),
                          undefined=jinja2.StrictUndefined, keep_trailing_newline=True)

SCORE_COLUMNS = ["label", "overall_score", "stop_scroll", "share_intent", "comment_intent",
                 "save_intent", "clarity", "first_choice_share"]


def _ttl_text(ttl) -> str:
    days = ttl.days
    return f"{days} days" if days >= 1 else f"{int(ttl.total_seconds() // 3600)} hours"


def to_jpeg(data: bytes, quality: int) -> bytes:
    img = Image.open(io.BytesIO(data))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=quality, optimize=True)
    return out.getvalue()


def scores_template_csv(payload: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(SCORE_COLUMNS)
    for v in payload["variations"]:
        w.writerow([v["label"]] + [""] * (len(SCORE_COLUMNS) - 1))
    return buf.getvalue().encode()


def _asset(variation: dict[str, Any], fmt: str) -> dict[str, Any] | None:
    return next((a for a in variation["assets"] if a["format"] == fmt), None)


def render_request_body(payload: dict[str, Any], *, link_ttl: str, attachments_included: bool,
                        include_csv: bool) -> tuple[str, str]:
    text = _env.get_template("brox_request_email.md.j2").render(
        **payload, link_ttl=link_ttl, attachments_included=attachments_included, include_csv=include_csv)
    first, _, rest = text.lstrip().partition("\n")
    if not first.startswith("Subject: "):
        raise ValueError("request template must start with a Subject line")
    return first[len("Subject: "):].strip(), rest.lstrip("\n")


def build_request_email(payload: dict[str, Any], cfg: BroxEmailConfig, blobs: BlobStore) -> OutgoingEmail:
    """Build the single request email carrying all three variations."""
    payload = copy.deepcopy(payload)
    ref = payload["workflow_ref_id"]
    ttl_seconds = int(cfg.signed_link_ttl.total_seconds())

    # fresh signed links to every format of every variation
    for v in payload["variations"]:
        for a in v["assets"]:
            a["public_url"] = blobs.signed_url(a["storage_path"], ttl_seconds)

    images: list[Attachment] = []
    for v in payload["variations"]:
        asset = _asset(v, "4x5") or v["assets"][0]
        data = blobs.get(asset["storage_path"])
        if cfg.attach_format == "jpg":
            data, ctype = to_jpeg(data, cfg.jpeg_quality), "image/jpeg"
        else:
            ctype = "image/png"
        images.append(Attachment(v["attachment_filenames"][0], ctype, data))

    include_images = sum(len(a.data) for a in images) <= cfg.max_total_attachment_mb * 1024 * 1024
    attachments = images if include_images else []
    if cfg.include_scores_template_csv:
        attachments.append(Attachment(f"{ref}_scores_template.csv", "text/csv", scores_template_csv(payload)))

    subject, body = render_request_body(payload, link_ttl=_ttl_text(cfg.signed_link_ttl),
                                        attachments_included=include_images,
                                        include_csv=cfg.include_scores_template_csv)
    return OutgoingEmail(
        sender=cfg.sender, to=[cfg.to], cc=list(cfg.cc), subject=subject, text_body=body,
        headers={cfg.custom_header: ref}, attachments=attachments,
        message_id=new_message_id(ref, cfg.message_id_domain),
    )


def build_thread_email(kind: str, request_row: dict[str, Any], cfg: BroxEmailConfig,
                       missing: list[str] | None = None) -> OutgoingEmail:
    """Reminder or follow-up, sent as a reply in the request's thread."""
    template = {"reminder": "brox_reminder_email.md.j2", "follow_up": "brox_followup_email.md.j2"}[kind]
    ref = request_row["workflow_ref_id"]
    sent_at = request_row.get("sent_at")
    body = _env.get_template(template).render(
        workflow_ref_id=ref, missing=missing or [],
        sent_at=sent_at.strftime("%Y-%m-%d %H:%M UTC") if sent_at else "earlier")
    subject = request_row["payload"]["email"]["subject"]
    return OutgoingEmail(
        sender=cfg.sender, to=[cfg.to], cc=list(cfg.cc),
        subject=subject if subject.lower().startswith("re:") else f"Re: {subject}",
        text_body=body, headers={cfg.custom_header: ref},
        message_id=new_message_id(f"{ref}-{kind}", cfg.message_id_domain),
        thread_id=request_row.get("thread_id"), in_reply_to=request_row.get("message_id"),
    )
