import copy

import pytest

from pipeline import state
from pipeline.brox.gateway import PermanentSendError, TransientSendError
from pipeline.brox.outbox import BroxOutbox, DuplicateRequestError, RequestRejected
from pipeline.db import as_utc

REF = "DH-BROX-20261211-NYKBOS-C0"


def test_send_builds_one_complete_email(tools, request_payload, gateway, engine, clock):
    res = tools.brox_send_request(request_payload)
    assert res["status"] == "sent"
    assert len(gateway.sent_log) == 1
    msg = gateway.last_sent()
    assert msg["To"] == "efe@brox.ai"
    assert msg["Subject"].startswith(f"[{REF}]")
    assert msg["X-DarkHorse-Workflow-ID"] == REF
    body = msg.get_body(preferencelist=("plain",)).get_content()
    for label in ("VARIATION A", "VARIATION B", "VARIATION C", "WHAT WE NEED BACK", REF):
        assert label in body
    names = [p.get_filename() for p in msg.iter_attachments()]
    assert names == [f"{REF}_Variation-A_4x5.jpg", f"{REF}_Variation-B_4x5.jpg",
                     f"{REF}_Variation-C_4x5.jpg", f"{REF}_scores_template.csv"]
    assert all(p.get_content_type() == "image/jpeg" for p in list(msg.iter_attachments())[:3])

    row = tools.outbox.get(REF)
    assert row["message_id"] == msg["Message-ID"]
    assert as_utc(row["response_due_at"]) - as_utc(row["sent_at"]) == tools.cfg.response_timeout
    assert state.get_run_state(engine, "run_20261211_nyk-bos") == state.AWAITING_BROX_RESPONSE
    assert state.events_for(engine, REF) == ["request_queued", "send_attempt", "sent"]


def test_duplicate_request_is_blocked(tools, request_payload, gateway, engine):
    tools.brox_send_request(request_payload)
    with pytest.raises(DuplicateRequestError) as exc:
        tools.brox_send_request(copy.deepcopy(request_payload))
    assert exc.value.status == "sent"
    tools.outbox.deliver_due()
    tools.outbox.deliver_one(REF)
    assert len(gateway.sent_log) == 1
    assert "duplicate_request_blocked" in state.events_for(engine, REF)


def test_same_run_and_cycle_with_other_ref_is_blocked(tools, request_payload):
    tools.brox_send_request(request_payload)
    other = copy.deepcopy(request_payload)
    other["workflow_ref_id"] = "DH-BROX-20261211-NYKBOSX-C0"
    other["email"]["idempotency_key"] = other["workflow_ref_id"]
    other["email"]["subject"] = other["email"]["subject"].replace(REF, other["workflow_ref_id"])
    with pytest.raises(DuplicateRequestError):
        tools.outbox.enqueue(other)


@pytest.mark.parametrize("mutate,msg", [
    (lambda p: p["email"].update(to="someone@else.com"), "recipient"),
    (lambda p: p["email"].update(subject="no ref here"), "subject"),
    (lambda p: p["variations"][2].update(label="Variation A"), "labelled"),
    (lambda p: p["consolidation"].update(must_include_preserved=False), "must_include"),
])
def test_integrity_rules(outbox, request_payload, mutate, msg):
    mutate(request_payload)
    with pytest.raises(RequestRejected, match=msg):
        outbox.enqueue(request_payload)


def test_transient_failure_retries_with_backoff(tools, request_payload, gateway, clock, engine):
    gateway.send_failures = [TransientSendError("503")]
    res = tools.brox_send_request(request_payload)
    assert res["status"] == "queued" and res["send_attempts"] == 1
    assert tools.outbox.deliver_due() == []             # not due yet
    clock.advance(seconds=61)
    results = tools.outbox.deliver_due()
    assert [r.status for r in results] == ["sent"]
    assert len(gateway.sent_log) == 1
    assert "send_retry_scheduled" in state.events_for(engine, REF)


def test_gives_up_after_max_attempts(tools, request_payload, gateway, clock, engine):
    gateway.send_failures = [TransientSendError("timeout")] * 5
    tools.brox_send_request(request_payload)
    for _ in range(5):
        clock.advance(hours=2)
        tools.outbox.deliver_due()
    row = tools.outbox.get(REF)
    assert row["status"] == "failed" and row["send_attempts"] == 5
    assert state.get_run_state(engine, "run_20261211_nyk-bos") == state.EMAIL_SEND_FAILED
    assert gateway.sent_log == []


def test_permanent_failure_stops_immediately(tools, request_payload, gateway, engine):
    gateway.send_failures = [PermanentSendError("invalid recipient")]
    res = tools.brox_send_request(request_payload)
    assert res["status"] == "failed" and res["send_attempts"] == 1
    assert state.events_for(engine, REF)[-1] == "send_failed"


def test_crash_after_send_is_reconciled_without_resending(outbox, request_payload, gateway, clock, engine):
    outbox.enqueue(request_payload)
    assert outbox._claim(REF)                       # worker claims the row ...
    from pipeline.brox.render import build_request_email
    gateway.send(build_request_email(request_payload, outbox.cfg, outbox.blobs))   # ... sends ... and crashes
    clock.advance(minutes=6)
    results = outbox.deliver_due()
    assert [r.status for r in results] == ["reconciled_sent"]
    assert len(gateway.sent_log) == 1
    row = outbox.get(REF)
    assert row["status"] == "sent" and row["thread_id"]
    assert state.get_run_state(engine, "run_20261211_nyk-bos") == state.AWAITING_BROX_RESPONSE


def test_crash_before_send_is_requeued_and_sent_once(outbox, request_payload, gateway, clock):
    outbox.enqueue(request_payload)
    assert outbox._claim(REF)                       # claimed, then crashed before sending
    clock.advance(minutes=6)
    results = outbox.deliver_due()
    assert [r.status for r in results] == ["requeued", "sent"]
    assert len(gateway.sent_log) == 1


def test_oversized_images_fall_back_to_links(engine, gateway, blobs, cfg, clock, request_payload):
    from dataclasses import replace
    small = replace(cfg, max_total_attachment_mb=0.00001)
    ob = BroxOutbox(engine, gateway, blobs, small, now=clock)
    ob.enqueue(request_payload)
    ob.deliver_one(REF)
    msg = gateway.last_sent()
    assert [p.get_filename() for p in msg.iter_attachments()] == [f"{REF}_scores_template.csv"]
    assert "images: see links below" in msg.get_body(preferencelist=("plain",)).get_content()


def test_provider_rewritten_message_id_is_stored(engine, blobs, cfg, clock, request_payload):
    from pipeline.brox.fake_gateway import FakeGateway
    gw = FakeGateway(rewrite_message_ids=True)
    ob = BroxOutbox(engine, gw, blobs, cfg, now=clock)
    ob.enqueue(request_payload)
    ob.deliver_one(REF)
    assert ob.get(REF)["message_id"].endswith("@provider.example>")
