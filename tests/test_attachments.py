import pytest

from pipeline.brox.attachments import AttachmentGate, NoopScanner, ScanResult
from pipeline.brox.gateway import Attachment
from pipeline.config import DEFAULT_ALLOWED_MIME


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with a text line (offsets computed so the xref table is valid)."""
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


class InfectedScanner:
    def scan(self, data):
        return ScanResult.INFECTED, "Eicar-Test-Signature"


class DownScanner:
    def scan(self, data):
        return ScanResult.ERROR, "ConnectionRefusedError"


@pytest.fixture
def gate(blobs):
    return AttachmentGate(blobs, DEFAULT_ALLOWED_MIME, 1, NoopScanner())


def test_pdf_text_is_extracted_and_stored(gate, blobs):
    res = gate.process(Attachment("report.pdf", "application/octet-stream", minimal_pdf("Variation C wins")), "runs/r/brox/x")
    assert res.record["accepted"] and res.record["mime_type"] == "application/pdf"
    assert "Variation C wins" in res.text
    assert blobs.exists(res.record["storage_path"])
    assert len(res.record["sha256"]) == 64


def test_type_is_checked_by_content_not_name(gate):
    res = gate.process(Attachment("report.pdf", "application/pdf", b"MZ\x90\x00" + b"\x00" * 100), "d")
    assert not res.record["accepted"] and res.record["rejection_reason"] == "type_not_allowed"


def test_size_limit(gate):
    res = gate.process(Attachment("big.csv", "text/csv", b"a," * (600 * 1024)), "d")
    assert res.record["rejection_reason"] == "too_large"


def test_malware_and_unavailable_scanner_reject(blobs):
    pdf = minimal_pdf("x")
    infected = AttachmentGate(blobs, DEFAULT_ALLOWED_MIME, 5, InfectedScanner()).process(Attachment("a.pdf", "", pdf), "d")
    assert infected.record["rejection_reason"] == "malware:Eicar-Test-Signature"
    down = AttachmentGate(blobs, DEFAULT_ALLOWED_MIME, 5, DownScanner()).process(Attachment("a.pdf", "", pdf), "d")
    assert down.record["rejection_reason"] == "scan_unavailable"


def test_path_traversal_in_filename_is_neutralised(gate):
    res = gate.process(Attachment("../../etc/scores.csv", "text/csv", b"label,score\nA,1\n"), "runs/r")
    assert res.record["filename"] == "scores.csv"
    assert res.record["storage_path"].startswith("runs/r/attachments/")
