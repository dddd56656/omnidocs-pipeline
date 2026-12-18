"""Pure-Python synthetic PDF fixture generator (no external dependencies, zero copyright issues)."""

from __future__ import annotations

from pathlib import Path


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text_stream(lines: list[tuple[int, int, int, str]]) -> bytes:
    """Build a minimal PDF content stream placing Helvetica lines at (x, y, font_size, text)."""
    commands = ["BT"]
    for x, y, size, text in lines:
        commands.append(f"/F1 {size} Tf")
        commands.append(f"1 0 0 1 {x} {y} Tm")
        commands.append(f"({_escape_pdf_text(text)}) Tj")
    commands.append("ET")
    return ("\n".join(commands) + "\n").encode("ascii")


def _image_stream() -> bytes:
    """Build a minimal PDF stream drawing an inline/XObject 2x2 RGB image."""
    return b"q\n240 0 0 120 72 540 cm\n/Im1 Do\nQ\n"


def _build_pdf_bytes(objects: list[bytes]) -> bytes:
    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_id, body in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        buf.extend(body)
        if not body.endswith(b"\n"):
            buf.extend(b"\n")
        buf.extend(b"endobj\n")

    xref_offset = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    buf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 10 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def build_sample_pdf(output_path: str | Path) -> Path:
    """Create a valid 3-page synthetic PDF: 2 text pages + 1 low-text page with an embedded RGB image."""
    page1_content = _text_stream(
        [
            (72, 760, 9, "OmniDocs Synthetic Architecture Spec - Confidential Lab Copy"),
            (72, 720, 16, "1. Pipeline Overview"),
            (72, 690, 11, "OmniDocs uses pypdf for page-by-page PDF text extraction."),
            (72, 670, 11, "The extractor computes SHA-256 hashes for cache manifests."),
            (72, 640, 11, "- Page-level low-text detection flags scanned pages"),
            (72, 622, 11, "- Embedded images record dimensions and digest metadata"),
            (72, 592, 11, "Module      Role               Runtime"),
            (72, 574, 11, "Extractor   PDF text parsing   pypdf"),
            (72, 556, 11, "Cleaner     Boilerplate diff   stdlib"),
            (72, 50, 9, "Page 1 of 3 - OmniDocs Demo Fixture"),
        ]
    )

    page2_content = _text_stream(
        [
            (72, 760, 9, "OmniDocs Synthetic Architecture Spec - Confidential Lab Copy"),
            (72, 720, 16, "2. Knowledge Graph Export"),
            (72, 690, 11, "TripleExtractor exports to JSONL, GraphML, and Cypher scripts."),
            (72, 670, 11, "Celery worker runs on Redis for distributed OCR queues."),
            (72, 640, 11, "Neo4j Community stores Entity nodes and RELATION edges."),
            (72, 608, 10, "from omnidocs.pdf_extractor import extract_pdf"),
            (72, 592, 10, "doc = extract_pdf('samples/sample_knowledge.pdf')"),
            (72, 50, 9, "Page 2 of 3 - OmniDocs Demo Fixture"),
        ]
    )

    # 2x2 uncompressed RGB image (12 bytes): blue, teal, slate, warm gray
    rgb_pixels = bytes(
        [
            30, 58, 95, 45, 130, 160,
            70, 90, 120, 210, 218, 226,
        ]
    )
    img_obj = (
        f"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB "
        f"/BitsPerComponent 8 /Length {len(rgb_pixels)} >>\nstream\n".encode("ascii")
        + rgb_pixels
        + b"\nendstream"
    )
    # Page 3 is intentionally image-only (zero extracted text -> triggers low-text & OCR hook!)
    page3_content = _image_stream()

    def stream_obj(data: bytes) -> bytes:
        return f"<< /Length {len(data)} >>\nstream\n".encode("ascii") + data + b"\nendstream"

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",  # 1
        b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>",  # 2
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 6 0 R >> >> /Contents 7 0 R >>",  # 3
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 6 0 R >> >> /Contents 8 0 R >>",  # 4
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /XObject << /Im1 11 0 R >> >> /Contents 9 0 R >>",  # 5
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",  # 6
        stream_obj(page1_content),  # 7
        stream_obj(page2_content),  # 8
        stream_obj(page3_content),  # 9
        b"<< /Title (OmniDocs Synthetic Knowledge Fixture) /Author (Su Weiwei) >>",  # 10
        img_obj,  # 11
    ]

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(_build_pdf_bytes(objects))
    return out
