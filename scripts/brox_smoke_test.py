"""Phase 0 smoke test for the Brox AI email channel.

Offline (default): runs the whole flow in memory: send → duplicate blocked → simulated Brox AI reply
with a scores CSV → match → report stored. No credentials needed.

    python scripts/brox_smoke_test.py

Live (Gmail): sends a real test request to an INTERNAL address you control (never to Brox AI), then
checks for your reply. Reply from that address in the same thread and attach any CSV or PDF.

    python scripts/brox_smoke_test.py --live --to you@yourcompany.com          # step 1: send
    python scripts/brox_smoke_test.py --live --to you@yourcompany.com --poll   # step 2: after replying
"""
from __future__ import annotations

import argparse
import copy
import io
import json
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from pipeline import state  # noqa: E402
from pipeline.brox.gateway import Attachment  # noqa: E402
from pipeline.brox.outbox import DuplicateRequestError  # noqa: E402

EXAMPLE = json.loads((ROOT / "examples" / "05_brox_request.json").read_text())
REPORT = json.loads((ROOT / "examples" / "05_brox_report.json").read_text())
STATE_FILE = ROOT / "var" / "smoke_state.json"


def make_payload(blobs, ref: str, run_id: str, game_id: str, to: str) -> dict:
    p = copy.deepcopy(EXAMPLE)
    old_ref = p["workflow_ref_id"]
    p.update(workflow_ref_id=ref, run_id=run_id, game_id=game_id)
    p["email"].update(to=to, idempotency_key=ref, subject=p["email"]["subject"].replace(old_ref, ref),
                      status="queued", send_attempts=0, message_id=None, provider_message_id=None,
                      thread_id=None, sent_at=None, response_due_at=None, reminders_sent=0)
    for v in p["variations"]:
        v["attachment_filenames"] = [f.replace(old_ref, ref) for f in v["attachment_filenames"]]
        for a in v["assets"]:
            a["storage_path"] = a["storage_path"].replace("run_20261211_nyk-bos", run_id)
            buf = io.BytesIO()
            Image.new("RGB", (a["width"] // 4, a["height"] // 4), (0, 107, 182)).save(buf, "PNG")
            blobs.put(a["storage_path"], buf.getvalue(), "image/png")
    return p


def offline() -> int:
    from pipeline.brox.fake_gateway import FakeGateway
    from pipeline.brox.service import build_service
    from pipeline.config import BroxEmailConfig
    from pipeline.db import create_all, make_engine
    from pipeline.storage import LocalBlobStore

    tmp = Path(tempfile.mkdtemp(prefix="dh-smoke-"))
    engine = make_engine(f"sqlite:///{tmp / 'smoke.db'}")
    create_all(engine)
    cfg = BroxEmailConfig(sender="ops@darkhorse.example", to="efe@brox.ai", allowed_reply_senders=("efe@brox.ai",),
                          allowed_reply_domains=("brox.ai",), malware_scan=False)
    gw, blobs = FakeGateway(), LocalBlobStore(tmp / "blobs")
    svc = build_service(engine, cfg, gw, blobs)
    ref = EXAMPLE["workflow_ref_id"]
    payload = make_payload(blobs, ref, EXAMPLE["run_id"], EXAMPLE["game_id"], cfg.to)

    print("1. send request      ->", svc.tools.brox_send_request(payload)["status"])
    try:
        svc.tools.brox_send_request(copy.deepcopy(payload))
    except DuplicateRequestError as exc:
        print("2. duplicate blocked ->", exc.status)
    row = svc.outbox.get(ref)
    gw.deliver(sender="Efe <efe@brox.ai>", subject=f"Re: {payload['email']['subject']}", thread_id=row["thread_id"],
               body="Hi team, report attached. Variation C is the winner.",
               attachments=[Attachment(f"{ref}_scores.csv", "text/csv",
                                       b"label,overall_score\nVariation C,8.12\nVariation A,7.36\nVariation B,6.16\n")])
    print("3. reply processed   ->", svc.tick()["replies"])
    resp = svc.tools.brox_get_response(ref)
    print("4. Agent 05 receives ->", len(resp["replies"]), "reply,", len(resp["replies"][0]["attachments"]), "attachment")
    print("5. report stored     ->", svc.tools.brox_store_report(copy.deepcopy(REPORT))["status"])
    print("   run state         ->", state.get_run_state(engine, EXAMPLE["run_id"]))
    print("   event log         ->", state.events_for(engine, ref))
    ok = state.get_run_state(engine, EXAMPLE["run_id"]) == state.REPORT_PROCESSED and len(gw.sent_log) == 1
    print("SMOKE TEST", "PASSED" if ok else "FAILED", f"(workdir {tmp})")
    return 0 if ok else 1


def live(to: str, poll: bool) -> int:
    from pipeline.brox.service import build_from_env

    svc = build_from_env()
    svc.cfg = replace(svc.cfg, to=to, allowed_reply_senders=(to.lower(),), allowed_reply_domains=())
    for part in (svc.outbox, svc.monitor, svc.scheduler, svc.tools):
        part.cfg = svc.cfg
    if svc.cfg.to.lower().endswith("@brox.ai"):
        print("Refusing: the live smoke test must go to an internal address, not Brox AI.")
        return 2
    if not poll:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
        ref, run_id = f"DH-BROX-{stamp[:8]}-SMOKE{stamp[8:]}-C0", f"run_{stamp[:8]}_smoke{stamp[8:]}"
        payload = make_payload(svc.blobs, ref, run_id, f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}_SMOKE@TEST", to)
        print(svc.tools.brox_send_request(payload))
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps({"ref": ref, "run_id": run_id}))
        print(f"Sent {ref} to {to}. Reply in the thread (attach a CSV or PDF), then run again with --poll.")
        return 0
    saved = json.loads(STATE_FILE.read_text())
    print(svc.tick())
    resp = svc.tools.brox_get_response(saved["ref"])
    print(f"{len(resp['replies'])} matched repl(ies); state = {state.get_run_state(svc.engine, saved['run_id'])}")
    return 0 if resp["replies"] else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--to", help="internal test address (live mode)")
    ap.add_argument("--poll", action="store_true")
    a = ap.parse_args()
    if a.live and not a.to:
        ap.error("--live needs --to")
    sys.exit(live(a.to, a.poll) if a.live else offline())
