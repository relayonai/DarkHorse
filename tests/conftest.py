import copy
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from pipeline.brox.attachments import AttachmentGate, NoopScanner
from pipeline.brox.fake_gateway import FakeGateway
from pipeline.brox.monitor import InboxMonitor
from pipeline.brox.outbox import BroxOutbox
from pipeline.brox.timeouts import TimeoutScheduler
from pipeline.brox.tools import BroxTools
from pipeline.config import BroxEmailConfig
from pipeline.db import create_all, make_engine, metadata
from pipeline.storage import LocalBlobStore

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
BROX = "efe@brox.ai"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 12, 3, 48, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


def png_bytes(w=40, h=50, color=(0, 107, 182)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def engine(tmp_path):
    """SQLite by default. Set TEST_DATABASE_URL (e.g. postgresql+psycopg://...) to run on Postgres."""
    url = os.environ.get("TEST_DATABASE_URL")
    eng = make_engine(url or f"sqlite:///{tmp_path / 'test.db'}")
    if url:
        metadata.drop_all(eng)
    create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def blobs(tmp_path):
    return LocalBlobStore(tmp_path / "blobs")


@pytest.fixture
def cfg():
    return BroxEmailConfig(sender="DarkHorse Ops <ops@darkhorse.example>", to=BROX,
                           allowed_reply_senders=(BROX,), allowed_reply_domains=("brox.ai",),
                           malware_scan=False)


@pytest.fixture
def gateway():
    return FakeGateway()


@pytest.fixture
def request_payload(blobs):
    """The worked-example request, reset to its pre-send state, with real image files in storage."""
    p = json.loads((EXAMPLES / "05_brox_request.json").read_text())
    p["email"].update(status="queued", send_attempts=0, message_id=None, provider_message_id=None,
                      thread_id=None, sent_at=None, response_due_at=None, reminders_sent=0)
    for v in p["variations"]:
        for a in v["assets"]:
            blobs.put(a["storage_path"], png_bytes(a["width"] // 27, a["height"] // 27), "image/png")
    return p


@pytest.fixture
def report_payload():
    return copy.deepcopy(json.loads((EXAMPLES / "05_brox_report.json").read_text()))


@pytest.fixture
def outbox(engine, gateway, blobs, cfg, clock):
    return BroxOutbox(engine, gateway, blobs, cfg, now=clock)


@pytest.fixture
def matched_events():
    return []


@pytest.fixture
def monitor(engine, gateway, blobs, cfg, clock, matched_events):
    gate = AttachmentGate(blobs, cfg.incoming_allowed_mime, cfg.incoming_max_file_mb, NoopScanner())
    return InboxMonitor(engine, gateway, blobs, cfg, gate, now=clock,
                        on_matched=lambda ref, rid: matched_events.append(("matched", ref, rid)),
                        on_late_reply=lambda ref, rid: matched_events.append(("late", ref, rid)))


@pytest.fixture
def timeouts_calls():
    return []


@pytest.fixture
def scheduler(engine, gateway, cfg, clock, timeouts_calls):
    return TimeoutScheduler(engine, gateway, cfg, now=clock,
                            on_timeout=lambda ref, policy: timeouts_calls.append((ref, policy)))


@pytest.fixture
def tools(engine, gateway, blobs, cfg, outbox, clock):
    return BroxTools(engine, gateway, blobs, cfg, outbox, now=clock)


@pytest.fixture
def sent_request(tools, request_payload, gateway):
    """A request that has been sent: returns (row, sent EmailMessage)."""
    tools.brox_send_request(request_payload)
    row = tools.outbox.get(request_payload["workflow_ref_id"])
    assert row["status"] == "sent"
    return row, gateway.last_sent()
