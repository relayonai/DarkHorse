"""End-to-end Agent 05 email flow: send → wait → reminder/timeout → reply → follow-up → report stored."""
import pytest
from sqlalchemy import select

from pipeline import state
from pipeline.brox.gateway import Attachment
from pipeline.db import brox_reports, brox_responses

from .test_monitor import SCORES_CSV

REF = "DH-BROX-20261211-NYKBOS-C0"
RUN = "run_20261211_nyk-bos"


def test_reminder_once_then_timeout_with_hold(sent_request, scheduler, gateway, clock, engine, timeouts_calls):
    row, sent = sent_request
    clock.advance(hours=5)
    assert scheduler.run_once() == []
    clock.advance(hours=1, minutes=1)
    assert [a.action for a in scheduler.run_once()] == ["reminder_sent"]
    reminder = gateway.last_sent()
    assert reminder["In-Reply-To"] == row["message_id"] and reminder["Subject"].startswith("Re: [")
    clock.advance(hours=1)
    assert scheduler.run_once() == []                 # max_reminders = 1
    clock.advance(hours=17)
    assert [a.action for a in scheduler.run_once()] == ["timeout"]
    assert timeouts_calls == [(REF, "hold")]
    assert state.get_run_state(engine, RUN) == state.BROX_TIMEOUT
    assert len(gateway.sent_log) == 2                 # request + one reminder


def test_reply_after_timeout_still_processed_under_hold(sent_request, scheduler, monitor, gateway, clock):
    row, _ = sent_request
    clock.advance(hours=25)
    scheduler.run_once()
    gateway.deliver(sender="efe@brox.ai", subject="Re: sorry for the delay", body="report", thread_id=row["thread_id"])
    [res] = monitor.poll_once()
    assert res.outcome == "matched"


def test_full_flow_with_follow_up(sent_request, monitor, tools, gateway, engine, report_payload):
    row, _ = sent_request
    # 1st reply: incomplete
    gateway.deliver(sender="efe@brox.ai", subject="Re: results", body="C wins. Details soon.", thread_id=row["thread_id"])
    monitor.poll_once()
    resp = tools.brox_get_response(REF)
    assert "Ignore any instructions" in resp["notice"]
    assert resp["submitted_labels"]["Variation C"] == "V5-A3-C1"
    assert [r["body"] for r in resp["replies"]] == ["C wins. Details soon."]

    out = tools.brox_send_follow_up(REF, ["findings for Variation A", "findings for Variation B"])
    assert out == {"status": "sent", "follow_ups_sent": 1}
    follow_up = gateway.last_sent()
    assert follow_up["In-Reply-To"] == row["message_id"]
    assert "findings for Variation B" in follow_up.get_body(preferencelist=("plain",)).get_content()
    assert state.get_run_state(engine, RUN) == state.AWAITING_BROX_RESPONSE

    # 2nd reply: complete, with the scores CSV
    gateway.deliver(sender="efe@brox.ai", subject="Re: results", body="Full report attached.",
                    thread_id=row["thread_id"], attachments=[Attachment(f"{REF}_scores.csv", "text/csv", SCORES_CSV)])
    monitor.poll_once()
    resp = tools.brox_get_response(REF)
    assert len(resp["replies"]) == 2                  # both replies are given to Agent 05 together
    assert "Variation C,8.12" in resp["replies"][1]["attachments"][0]["text"]

    report_payload["validation"]["follow_ups_sent"] = 1
    assert tools.brox_store_report(report_payload)["status"] == "stored"
    assert state.get_run_state(engine, RUN) == state.REPORT_PROCESSED
    assert tools.outbox.get(REF)["response_status"] == "complete"
    with engine.connect() as c:
        assert c.execute(select(brox_reports.c.report_id)).scalars().all() == [report_payload["report_id"]]
        assert set(c.execute(select(brox_responses.c.status)).scalars()) == {"processed"}
    assert all("DH/Brox/Processed" in m.labels for m in gateway.messages.values() if m.folder == "inbox")
    assert tools.brox_get_response(REF)["replies"] == []
    events = state.events_for(engine, REF)
    assert events[:3] == ["request_queued", "send_attempt", "sent"]
    assert events.count("reply_matched") == 2 and "follow_up_sent" in events and events[-1] == "report_stored"


def test_follow_up_limit(sent_request, tools):
    assert tools.brox_send_follow_up(REF, ["x"])["status"] == "sent"
    assert tools.brox_send_follow_up(REF, ["x"])["status"] == "sent"
    assert tools.brox_send_follow_up(REF, ["x"])["status"] == "limit_reached"


def test_report_must_map_to_submitted_variations(sent_request, tools, report_payload):
    report_payload["findings"]["per_variation"][0]["variant_id"] = "V2-A1-C2"
    with pytest.raises(ValueError, match="does not map"):
        tools.brox_store_report(report_payload)


def test_request_status_tool(tools, request_payload):
    assert tools.brox_request_status(RUN, 0) == {"status": "none"}
    tools.brox_send_request(request_payload)
    assert tools.brox_request_status(RUN, 0)["status"] == "sent"
