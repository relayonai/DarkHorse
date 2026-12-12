"""Incoming attachment gate: type check by content, size limit, malware scan, hashing, storage, text extraction.

Attachments are never executed. Office files are parsed as data only, and macro-enabled files are rejected.
"""
from __future__ import annotations

import hashlib
import io
import json
import socket
import struct
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol

import filetype

from ..storage import BlobStore
from .gateway import Attachment

TEXT_TYPES = {".csv": "text/csv", ".json": "application/json", ".txt": "text/plain", ".md": "text/plain"}
OOXML = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word/",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xl/",
}
MAX_EXTRACT_CHARS = 200_000


# --- malware scanning ------------------------------------------------------------------------

class ScanResult:
    CLEAN = "clean"
    INFECTED = "infected"
    ERROR = "error"


class Scanner(Protocol):
    def scan(self, data: bytes) -> tuple[str, str | None]:
        """Return (ScanResult.*, detail)."""


class NoopScanner:
    """For development only (malware_scan: false)."""

    def scan(self, data: bytes) -> tuple[str, str | None]:
        return ScanResult.CLEAN, None


class ClamdScanner:
    """ClamAV daemon over TCP using the INSTREAM protocol."""

    def __init__(self, host: str = "127.0.0.1", port: int = 3310, timeout: float = 30.0, chunk: int = 64 * 1024):
        self.host, self.port, self.timeout, self.chunk = host, port, timeout, chunk

    def scan(self, data: bytes) -> tuple[str, str | None]:
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
                s.sendall(b"zINSTREAM\0")
                for i in range(0, len(data), self.chunk):
                    part = data[i:i + self.chunk]
                    s.sendall(struct.pack("!L", len(part)) + part)
                s.sendall(struct.pack("!L", 0))
                reply = s.recv(4096).decode(errors="replace").strip("\0\n ")
        except OSError as exc:
            return ScanResult.ERROR, type(exc).__name__
        if reply.endswith("OK"):
            return ScanResult.CLEAN, None
        if "FOUND" in reply:
            return ScanResult.INFECTED, reply.split(":", 1)[-1].replace("FOUND", "").strip()
        return ScanResult.ERROR, reply[:200]


# --- gate ---------------------------------------------------------------------------------

@dataclass
class GateResult:
    record: dict                 # matches 05_brox_report attachments[] item
    text: str | None             # extracted text (accepted files only)


def _detect_mime(att: Attachment) -> str | None:
    kind = filetype.guess(att.data)
    if kind is not None:
        return kind.mime
    ext = PurePosixPath(att.filename.lower()).suffix
    if ext in TEXT_TYPES:
        try:
            att.data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return None if b"\x00" in att.data else TEXT_TYPES[ext]
    return None


def _ooxml_check(data: bytes, mime: str) -> str | None:
    """Return a rejection reason for unsafe/mislabelled OOXML packages, else None."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
    except zipfile.BadZipFile:
        return "corrupt_office_file"
    if any(n.lower().endswith("vbaproject.bin") for n in names):
        return "macro_enabled"
    if not any(n.startswith(OOXML[mime]) for n in names):
        return "type_mismatch"
    return None


def _resolve_zip_mime(att: Attachment, mime: str) -> str:
    """filetype reports OOXML as zip in some versions; use the package layout and extension."""
    if mime != "application/zip":
        return mime
    ext = PurePosixPath(att.filename.lower()).suffix
    guess = {".docx": next(iter(OOXML)), ".xlsx": list(OOXML)[1]}.get(ext)
    return guess or mime


def extract_text(data: bytes, mime: str) -> str:
    if mime == "application/pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    elif mime.endswith("wordprocessingml.document"):
        import docx
        doc = docx.Document(io.BytesIO(data))
        lines = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                lines.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(lines)
    elif mime.endswith("spreadsheetml.sheet"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        lines = []
        for ws in wb.worksheets:
            lines.append(f"# sheet: {ws.title}")
            for row in ws.iter_rows(values_only=True):
                lines.append(",".join("" if c is None else str(c) for c in row))
        text = "\n".join(lines)
    elif mime == "application/json":
        text = json.dumps(json.loads(data.decode("utf-8")), indent=2, ensure_ascii=False)
    elif mime.startswith("text/"):
        text = data.decode("utf-8")
    else:
        return ""                  # images: kept for vision reading, no text
    return text[:MAX_EXTRACT_CHARS]


class AttachmentGate:
    def __init__(self, blobs: BlobStore, allowed_mime: tuple[str, ...], max_file_mb: float,
                 scanner: Scanner):
        self.blobs = blobs
        self.allowed = set(allowed_mime)
        self.max_bytes = int(max_file_mb * 1024 * 1024)
        self.scanner = scanner

    def process(self, att: Attachment, storage_dir: str) -> GateResult:
        digest = hashlib.sha256(att.data).hexdigest()
        safe_name = PurePosixPath(att.filename.replace("\\", "/")).name or "unnamed"
        record = {"filename": safe_name, "mime_type": att.content_type, "size_bytes": len(att.data),
                  "sha256": digest, "storage_path": "", "accepted": False, "text_extracted": False}

        def reject(reason: str) -> GateResult:
            record["rejection_reason"] = reason
            return GateResult(record, None)

        if len(att.data) > self.max_bytes:
            return reject("too_large")
        mime = _detect_mime(att)
        if mime is None:
            return reject("unknown_type")
        mime = _resolve_zip_mime(att, mime)
        record["mime_type"] = mime
        if mime not in self.allowed:
            return reject("type_not_allowed")
        if mime in OOXML:
            reason = _ooxml_check(att.data, mime)
            if reason:
                return reject(reason)
        status, detail = self.scanner.scan(att.data)
        if status == ScanResult.INFECTED:
            return reject(f"malware:{detail}")
        if status != ScanResult.CLEAN:
            return reject("scan_unavailable")

        # store under a hash prefix so two files with the same name never overwrite each other
        record["storage_path"] = self.blobs.put(f"{storage_dir}/attachments/{digest[:12]}_{safe_name}",
                                                att.data, mime)
        record["accepted"] = True
        try:
            text = extract_text(att.data, mime)
        except Exception as exc:  # noqa: BLE001 - a broken document must not stop the report
            record["extraction_error"] = type(exc).__name__
            text = ""
        record["text_extracted"] = bool(text)
        return GateResult(record, text or None)
