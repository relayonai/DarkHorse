"""Wire the Brox AI email channel together and run its background loop.

    python -m pipeline.brox.service --once          # one tick: deliver, monitor, timeouts
    python -m pipeline.brox.service --interval 60   # run forever

Environment:
    DATABASE_URL          default sqlite:///var/darkhorse.db  (Supabase: postgresql+psycopg://...)
    BROX_CONFIG           default config/brox.yaml
    BLOB_BACKEND          local (default) | supabase
    BLOB_ROOT             default var/blobs                    (local backend)
    SUPABASE_URL, SUPABASE_SERVICE_KEY, SUPABASE_BUCKET (default content)   (supabase backend)
    GMAIL_TOKEN_FILE      OAuth token from scripts/gmail_authorize.py   (provider gmail_api)
    CLAMD_HOST, CLAMD_PORT  ClamAV daemon (when malware_scan is true)
"""
from __future__ import annotations

import argparse
import logging
import os
import threading
from dataclasses import dataclass
from typing import Callable

from sqlalchemy.engine import Engine

from ..config import BroxEmailConfig, load_brox_config, load_env_file
from ..db import create_all, make_engine
from ..storage import BlobStore, LocalBlobStore, SupabaseBlobStore
from .attachments import AttachmentGate, ClamdScanner, NoopScanner, Scanner
from .gateway import EmailGateway
from .monitor import InboxMonitor
from .outbox import BroxOutbox
from .timeouts import TimeoutScheduler
from .tools import BroxTools

log = logging.getLogger("darkhorse.brox")


@dataclass
class BroxService:
    engine: Engine
    cfg: BroxEmailConfig
    gateway: EmailGateway
    blobs: BlobStore
    outbox: BroxOutbox
    monitor: InboxMonitor
    scheduler: TimeoutScheduler
    tools: BroxTools

    def tick(self) -> dict:
        delivered = self.outbox.deliver_due()
        replies = self.monitor.poll_once()
        timing = self.scheduler.run_once()
        summary = {"delivered": [(d.workflow_ref_id, d.status) for d in delivered],
                   "replies": [(r.provider_message_id, r.outcome, r.workflow_ref_id) for r in replies],
                   "timeouts": [(t.workflow_ref_id, t.action) for t in timing]}
        if any(summary.values()):
            log.info("tick %s", summary)
        return summary

    def run_forever(self, interval_seconds: int = 60, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep the loop alive; the error is logged with traceback
                log.exception("brox tick failed")
            stop.wait(interval_seconds)


def gmail_query(cfg: BroxEmailConfig) -> str:
    senders = list(cfg.allowed_reply_senders) + list(cfg.allowed_reply_domains) + ["mailer-daemon", "postmaster"]
    return f"from:({' OR '.join(senders)}) newer_than:14d -in:sent"


def build_service(engine: Engine, cfg: BroxEmailConfig, gateway: EmailGateway, blobs: BlobStore,
                  scanner: Scanner | None = None,
                  on_matched: Callable[[str, str], None] | None = None,
                  on_late_reply: Callable[[str, str], None] | None = None,
                  on_timeout: Callable[[str, str], None] | None = None, now=None) -> BroxService:
    kw = {"now": now} if now else {}
    scanner = scanner or (ClamdScanner() if cfg.malware_scan else NoopScanner())
    gate = AttachmentGate(blobs, cfg.incoming_allowed_mime, cfg.incoming_max_file_mb, scanner)
    outbox = BroxOutbox(engine, gateway, blobs, cfg, **kw)
    return BroxService(
        engine=engine, cfg=cfg, gateway=gateway, blobs=blobs, outbox=outbox,
        monitor=InboxMonitor(engine, gateway, blobs, cfg, gate, on_matched=on_matched,
                             on_late_reply=on_late_reply, **kw),
        scheduler=TimeoutScheduler(engine, gateway, cfg, on_timeout=on_timeout, **kw),
        tools=BroxTools(engine, gateway, blobs, cfg, outbox, **kw),
    )


def blobs_from_env() -> BlobStore:
    if os.environ.get("BLOB_BACKEND", "local") == "supabase":
        return SupabaseBlobStore(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"],
                                 os.environ.get("SUPABASE_BUCKET", "content"))
    return LocalBlobStore(os.environ.get("BLOB_ROOT", "var/blobs"))


def build_from_env(**callbacks) -> BroxService:
    cfg = load_brox_config(os.environ.get("BROX_CONFIG", "config/brox.yaml")).email
    url = os.environ.get("DATABASE_URL", "sqlite:///var/darkhorse.db")
    if url.startswith("sqlite:///"):
        os.makedirs(os.path.dirname(url.removeprefix("sqlite:///")) or ".", exist_ok=True)
    engine = make_engine(url)
    if engine.dialect.name == "sqlite":
        create_all(engine)              # Postgres/Supabase: apply supabase/migrations instead
    if cfg.provider == "gmail_api":
        from .gmail_gateway import GmailGateway, build_service as gmail_service
        gateway = GmailGateway(gmail_service(os.environ["GMAIL_TOKEN_FILE"]), gmail_query(cfg), cfg.labels.all())
    elif cfg.provider == "fake":
        from .fake_gateway import FakeGateway
        gateway = FakeGateway()
    else:
        raise ValueError(f"unsupported email provider: {cfg.provider}")
    scanner = None
    if cfg.malware_scan:
        scanner = ClamdScanner(os.environ.get("CLAMD_HOST", "127.0.0.1"), int(os.environ.get("CLAMD_PORT", 3310)))
    return build_service(engine, cfg, gateway, blobs_from_env(), scanner=scanner, **callbacks)


def main() -> None:
    ap = argparse.ArgumentParser(description="DarkHorse Brox AI email channel worker")
    ap.add_argument("--once", action="store_true", help="run a single tick and exit")
    ap.add_argument("--interval", type=int, default=60, help="seconds between ticks")
    args = ap.parse_args()
    load_env_file(".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    svc = build_from_env()
    if args.once:
        print(svc.tick())
    else:
        svc.run_forever(args.interval)


if __name__ == "__main__":
    main()
