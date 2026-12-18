"""Real page-by-page PDF extraction with SHA-256 caching and OCR fallback hooks."""

from __future__ import annotations

import hashlib
import io
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import CacheManifest, DocumentExtraction, ImageMetadata, OutlineItem, PageExtraction
from .ocr_adapter import OCRAdapter

DEFAULT_LOW_TEXT_THRESHOLD = 30
_WS_RE = re.compile(r"\s+")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def compute_file_sha256(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest of a file in streaming chunks."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_filename(raw_name: str, fallback: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", raw_name).strip("._")
    return cleaned or fallback


def _probe_image_dimensions(image_bytes: bytes, image_obj: Any = None) -> tuple[int | None, int | None]:
    pil_image = getattr(image_obj, "image", None)
    if pil_image is not None and hasattr(pil_image, "size"):
        size = pil_image.size
        if isinstance(size, tuple) and len(size) == 2:
            return int(size[0]), int(size[1])

    try:
        from PIL import Image  # optional

        with Image.open(io.BytesIO(image_bytes)) as opened:
            return int(opened.width), int(opened.height)
    except Exception:
        return None, None


def _extract_outline(reader: Any, nodes: Any = None, level: int = 1) -> list[OutlineItem]:
    items: list[OutlineItem] = []
    if nodes is None:
        try:
            nodes = reader.outline
        except Exception:
            return items

    for node in nodes or []:
        if isinstance(node, list):
            items.extend(_extract_outline(reader, node, level=level + 1))
            continue
        title = str(getattr(node, "title", None) or (node.get("/Title") if isinstance(node, dict) else "")).strip()
        if not title:
            continue
        page_num: int | None = None
        try:
            page_num = int(reader.get_destination_page_number(node)) + 1
        except Exception:
            page_num = None
        items.append(OutlineItem(title=title, level=level, page_number=page_num))
    return items


def _load_manifest(manifest_path: Path) -> CacheManifest:
    if not manifest_path.exists():
        return CacheManifest()
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return CacheManifest.from_dict(data)
    except (json.JSONDecodeError, KeyError, TypeError):
        return CacheManifest()


def _save_manifest(manifest_path: Path, manifest: CacheManifest) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _cache_key(sha256: str, low_text_threshold: int, ocr_name: str | None) -> str:
    return f"{sha256}:thr={low_text_threshold}:ocr={ocr_name or 'none'}"


def _extract_page_images(
    page: Any,
    page_number: int,
    extract_images_dir: Path | None,
) -> tuple[list[ImageMetadata], list[tuple[ImageMetadata, bytes]]]:
    metas: list[ImageMetadata] = []
    payloads: list[tuple[ImageMetadata, bytes]] = []
    try:
        images = list(getattr(page, "images", []) or [])
    except Exception as exc:
        metas.append(
            ImageMetadata(
                page_number=page_number,
                index=0,
                name=f"page_{page_number}_unreadable",
                size_bytes=0,
                sha256="",
                error=str(exc),
            )
        )
        return metas, payloads

    for idx, img in enumerate(images):
        fallback_name = f"page_{page_number}_img_{idx + 1}.bin"
        raw_name = str(getattr(img, "name", fallback_name) or fallback_name)
        safe_name = _safe_filename(raw_name, fallback_name)
        try:
            data = bytes(getattr(img, "data", b""))
            digest = hashlib.sha256(data).hexdigest()
            width, height = _probe_image_dimensions(data, img)
            saved_path: str | None = None
            if extract_images_dir is not None and data:
                extract_images_dir.mkdir(parents=True, exist_ok=True)
                out_file = extract_images_dir / f"p{page_number:04d}_{idx + 1:02d}_{safe_name}"
                out_file.write_bytes(data)
                saved_path = str(out_file)
            meta = ImageMetadata(
                page_number=page_number,
                index=idx + 1,
                name=safe_name,
                size_bytes=len(data),
                sha256=digest,
                width=width,
                height=height,
                saved_path=saved_path,
            )
            metas.append(meta)
            payloads.append((meta, data))
        except Exception as exc:
            metas.append(
                ImageMetadata(
                    page_number=page_number,
                    index=idx + 1,
                    name=safe_name,
                    size_bytes=0,
                    sha256="",
                    error=str(exc),
                )
            )
    return metas, payloads


def extract_pdf(
    pdf_path: str | Path,
    *,
    cache_dir: str | Path | None = None,
    extract_images_dir: str | Path | None = None,
    low_text_threshold: int = DEFAULT_LOW_TEXT_THRESHOLD,
    ocr_adapter: OCRAdapter | None = None,
    force: bool = False,
) -> DocumentExtraction:
    """Extract a PDF page-by-page using pypdf with SHA-256 caching and optional OCR fallback."""
    source = Path(pdf_path)
    if not source.exists():
        raise FileNotFoundError(f"PDF file not found: {source}")

    file_sha256 = compute_file_sha256(source)
    ocr_name = ocr_adapter.name if ocr_adapter is not None else None
    key = _cache_key(file_sha256, low_text_threshold, ocr_name)

    cache_root = Path(cache_dir) if cache_dir is not None else None
    manifest_path = cache_root / "manifest.json" if cache_root is not None else None
    if cache_root is not None and manifest_path is not None and not force:
        manifest = _load_manifest(manifest_path)
        entry = manifest.entries.get(key)
        if entry:
            cached_json = cache_root / entry["extracted_json"]
            if cached_json.exists():
                doc = DocumentExtraction.from_dict(json.loads(cached_json.read_text(encoding="utf-8")))
                doc.cache_hit = True
                return doc

    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError(
            "pypdf is required for PDF extraction. Install with: pip install pypdf"
        ) from exc

    t0 = time.perf_counter()
    reader = PdfReader(str(source))
    metadata_title = ""
    if reader.metadata and getattr(reader.metadata, "title", None):
        metadata_title = str(reader.metadata.title).strip()
    title = metadata_title or source.stem

    outline = _extract_outline(reader)
    images_out = Path(extract_images_dir) if extract_images_dir is not None else None

    pages: list[PageExtraction] = []
    low_text_pages: list[int] = []
    total_chars = 0
    total_images = 0

    for page_idx, page in enumerate(reader.pages, start=1):
        try:
            raw_text = page.extract_text() or ""
        except Exception:
            raw_text = ""
        raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
        non_ws = len(_WS_RE.sub("", raw_text))
        image_metas, image_payloads = _extract_page_images(page, page_idx, images_out)
        valid_images = [img for img in image_metas if img.error is None]
        is_low_text = non_ws < low_text_threshold
        is_image_only_hint = is_low_text and len(valid_images) > 0

        ocr_applied = False
        used_ocr_backend: str | None = None
        ocr_warnings: list[str] = []

        if is_low_text and ocr_adapter is not None and image_payloads:
            ocr_texts: list[str] = []
            for img_meta, img_bytes in image_payloads:
                if not img_bytes:
                    continue
                try:
                    res = ocr_adapter.extract_image(
                        img_bytes,
                        filename=img_meta.name,
                        page_number=page_idx,
                    )
                    if res.text.strip():
                        ocr_texts.append(res.text.strip())
                    ocr_warnings.extend(res.warnings)
                    used_ocr_backend = res.backend
                    ocr_applied = True
                except Exception as exc:
                    ocr_warnings.append(f"OCR failed for {img_meta.name}: {exc}")
            if ocr_texts:
                merged_ocr = "\n\n".join(ocr_texts)
                raw_text = f"{raw_text}\n\n{merged_ocr}".strip() if raw_text else merged_ocr
                non_ws = len(_WS_RE.sub("", raw_text))

        if is_low_text:
            low_text_pages.append(page_idx)
        total_chars += len(raw_text)
        total_images += len(image_metas)

        pages.append(
            PageExtraction(
                page_number=page_idx,
                raw_text=raw_text,
                char_count=len(raw_text),
                non_ws_char_count=non_ws,
                is_low_text=is_low_text,
                is_image_only_hint=is_image_only_hint,
                images=image_metas,
                ocr_applied=ocr_applied,
                ocr_backend=used_ocr_backend,
                ocr_warnings=ocr_warnings,
            )
        )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    doc = DocumentExtraction(
        source_file=source.name,
        title=title,
        sha256=file_sha256,
        page_count=len(pages),
        chars_total=total_chars,
        low_text_threshold=low_text_threshold,
        low_text_pages=low_text_pages,
        image_count=total_images,
        extracted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        elapsed_ms=round(elapsed_ms, 2),
        ocr_backend=ocr_name,
        outline=outline,
        pages=pages,
        cache_hit=False,
    )

    if cache_root is not None and manifest_path is not None:
        cache_root.mkdir(parents=True, exist_ok=True)
        extracted_filename = f"{file_sha256[:16]}_thr{low_text_threshold}_{ocr_name or 'none'}.json"
        extracted_path = cache_root / extracted_filename
        extracted_path.write_text(
            json.dumps(doc.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        manifest = _load_manifest(manifest_path)
        manifest.entries[key] = {
            "source_file": source.name,
            "sha256": file_sha256,
            "page_count": doc.page_count,
            "chars_total": doc.chars_total,
            "low_text_pages": doc.low_text_pages,
            "image_count": doc.image_count,
            "low_text_threshold": low_text_threshold,
            "ocr_backend": ocr_name,
            "extracted_json": extracted_filename,
            "updated_at": doc.extracted_at,
        }
        _save_manifest(manifest_path, manifest)

    return doc
