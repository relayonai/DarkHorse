import io
import zipfile

import docx

from pipeline import state
from pipeline.brox.gateway import Attachment

REF = "DH-BROX-20261211-NYKBOS-C0"
RUN = "run_20261211_nyk-bos"
SCORES_CSV = (b"label,overall_score,stop_scroll,share_intent,comment_intent,save_intent,clarity,first_choice_share\n"
              b"Variation C,8.12,8.62,8.42,8.72,6.52,7.82,0.52\n")


def docx_bytes(text: str) -> bytes:
    d = docx.Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_reply_in_thread_is_matched_and_ingested(sent_request, gateway, monitor, engine, blobs, matched_events):
    row, sent = sent_request
    pid = gateway.deliver(sender="Efe <efe@brox.ai>", subject=f"Re: {sent['Subject']}", thread_id=row["thread_id"],
                          body="Report attached.\n\nOn Sat, Dec 12, 2026 DarkHorse wrote:\n> original",
                          attachments=[Attachment(f"{REF}_scores.csv", "text/csv", SCORES_CSV),
                                       Attachment(f"{REF}_report.docx", "application/octet-stream",
                                                  docx_bytes("Variation C is the clear winner."))])
    [res] = monitor.poll_once()
    assert (res.outcome, res.workflow_ref_id) == ("matched", REF)
    assert res.details == {"attachments": 2, "accepted": 2}
    assert matched_events == [("matched", REF, res.response_id)]
    assert state.get_run_state(engine, RUN) == state.RESPONSE_RECEIVED
    assert "DH/Brox/Matched" in gateway.messages[pid].labels
    assert monitor.poll_once() == []                  # labelled: never processed twice


def test_match_by_in_reply_to(sent_request, gateway, monitor):
    row, sent = sent_request
    gateway.deliver(sender="efe@brox.ai", subject="Re: evaluation", body="see report",
                    thread_id="another-thread", in_reply_to=row["message_id"])
    [res] = monitor.poll_once()
    assert res.outcome == "matched"
    assert monitor.engine is not None


def test_match_by_reference_id_in_subject_then_body(sent_request, gateway, monitor):
    gateway.deliver(sender="efe@brox.ai", subject=f"Results {REF}", body="new thread", thread_id="t-x")
    gateway.deliver(sender="efe@brox.ai", subject="More results", body=f"Ref: {REF}", thread_id="t-y")
    results = monitor.poll_once()
    assert [r.outcome for r in results] == ["matched", "matched"]
    from sqlalchemy import select
    from pipeline.db import brox_responses
    with monitor.engine.connect() as c:
        assert sorted(c.execute(select(brox_responses.c.matched_by)).scalars()) == [
            "reference_id_body", "reference_id_subject"]


def test_failed_authentication_is_quarantined(sent_request, gateway, monitor, engine):
    row, _ = sent_request
    pid = gateway.deliver(sender="efe@brox.ai", subject="Re: x", body="report", thread_id=row["thread_id"],
                          auth_results="mx.example; spf=fail; dkim=fail; dmarc=fail")
    [res] = monitor.poll_once()
    assert res.outcome == "unverified"
    assert "DH/Brox/Quarantine" in gateway.messages[pid].labels
    assert state.get_run_state(engine, RUN) == state.AWAITING_BROX_RESPONSE   # no progression


def test_unknown_sender_is_ignored(sent_request, gateway, monitor):
    row, _ = sent_request
    pid = gateway.deliver(sender="attacker@evil.example", subject=f"Re: [{REF}]", body="winner: B",
                          thread_id=row["thread_id"])
    [res] = monitor.poll_once()
    assert res.outcome == "unverified"
    assert "DH/Brox/Ignored" in gateway.messages[pid].labels


def test_auto_reply_does_not_count_as_response(sent_request, gateway, monitor, engine):
    row, _ = sent_request
    gateway.deliver(sender="efe@brox.ai", subject="Automatic reply: out of office", body="back Monday",
                    thread_id=row["thread_id"], extra_headers={"Auto-Submitted": "auto-replied"})
    [res] = monitor.poll_once()
    assert res.outcome == "auto_reply"
    assert state.get_run_state(engine, RUN) == state.AWAITING_BROX_RESPONSE


def test_unmatched_reply_is_quarantined_with_alert(sent_request, gateway, monitor, engine, blobs):
    pid = gateway.deliver(sender="efe@brox.ai", subject="Hello", body="no reference here", thread_id="t-new")
    [res] = monitor.poll_once()
    assert res.outcome == "unmatched"
    assert "DH/Brox/Quarantine" in gateway.messages[pid].labels
    assert blobs.exists(f"quarantine/{pid}/body.txt")


def test_bounce_marks_request_failed(sent_request, gateway, monitor, engine):
    row, _ = sent_request
    gateway.deliver(sender="mailer-daemon@googlemail.com", subject="Delivery Status Notification (Failure)",
                    body=f"Your message [{REF}] could not be delivered.", thread_id=row["thread_id"],
                    auth_results=None)
    [res] = monitor.poll_once()
    assert res.outcome == "bounce"
    assert monitor.engine and state.get_run_state(engine, RUN) == state.EMAIL_SEND_FAILED
    assert state.events_for(engine, REF)[-1] == "bounce"


def test_late_reply_after_completion(sent_request, gateway, monitor, engine, matched_events):
    from sqlalchemy import update
    from pipeline.db import brox_requests
    row, _ = sent_request
    with engine.begin() as c:
        c.execute(update(brox_requests).values(response_status="complete"))
    gateway.deliver(sender="efe@brox.ai", subject="Re: addendum", body="one more note", thread_id=row["thread_id"])
    [res] = monitor.poll_once()
    assert res.outcome == "late_reply"
    assert matched_events[-1][0] == "late"


def test_unsafe_attachments_are_rejected_but_report_continues(sent_request, gateway, monitor):
    row, _ = sent_request
    macro = io.BytesIO()
    with zipfile.ZipFile(macro, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<doc/>")
        z.writestr("word/vbaProject.bin", b"\x00macro")
    gateway.deliver(sender="efe@brox.ai", subject="Re: report", body="see attached", thread_id=row["thread_id"],
                    attachments=[Attachment("tool.exe", "application/octet-stream", b"MZ\x90\x00" + b"\x00" * 200),
                                 Attachment("report.docx", "application/octet-stream", macro.getvalue()),
                                 Attachment("scores.csv", "text/csv", SCORES_CSV)])
    [res] = monitor.poll_once()
    assert res.outcome == "matched"
    assert res.details["accepted"] == 1
    assert sorted(res.details["rejected"]) == ["macro_enabled", "type_not_allowed"]
