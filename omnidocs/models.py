"""Shared data models for omnidocs-pipeline (pure stdlib)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class ImageMetadata:
    """Metadata recorded for an embedded PDF image."""

    page_number: int
    index: int
    name: str
    size_bytes: int
    sha256: str
    width: int | None = None
    height: int | None = None
    saved_path: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImageMetadata":
        return cls(**data)


@dataclass(slots=True)
class OutlineItem:
    """PDF outline/bookmark entry."""

    title: str
    level: int
    page_number: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OutlineItem":
        return cls(**data)


@dataclass(slots=True)
class OCRResult:
    """Normalized response returned by any OCR/VLM adapter."""

    text: str
    backend: str
    confidence: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PageExtraction:
    """Extracted text and diagnostic signals for a single PDF page."""

    page_number: int
    raw_text: str
    char_count: int
    non_ws_char_count: int
    is_low_text: bool
    is_image_only_hint: bool
    images: list[ImageMetadata] = field(default_factory=list)
    ocr_applied: bool = False
    ocr_backend: str | None = None
    ocr_warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "raw_text": self.raw_text,
            "char_count": self.char_count,
            "non_ws_char_count": self.non_ws_char_count,
            "is_low_text": self.is_low_text,
            "is_image_only_hint": self.is_image_only_hint,
            "images": [img.to_dict() for img in self.images],
            "ocr_applied": self.ocr_applied,
            "ocr_backend": self.ocr_backend,
            "ocr_warnings": list(self.ocr_warnings),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PageExtraction":
        return cls(
            page_number=data["page_number"],
            raw_text=data["raw_text"],
            char_count=data["char_count"],
            non_ws_char_count=data["non_ws_char_count"],
            is_low_text=data["is_low_text"],
            is_image_only_hint=data["is_image_only_hint"],
            images=[ImageMetadata.from_dict(item) for item in data.get("images", [])],
            ocr_applied=data.get("ocr_applied", False),
            ocr_backend=data.get("ocr_backend"),
            ocr_warnings=list(data.get("ocr_warnings", [])),
        )


@dataclass(slots=True)
class DocumentExtraction:
    """Full page-by-page extraction output with summary metadata."""

    source_file: str
    title: str
    sha256: str
    page_count: int
    chars_total: int
    low_text_threshold: int
    low_text_pages: list[int]
    image_count: int
    extracted_at: str
    elapsed_ms: float
    ocr_backend: str | None
    outline: list[OutlineItem] = field(default_factory=list)
    pages: list[PageExtraction] = field(default_factory=list)
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "title": self.title,
            "sha256": self.sha256,
            "page_count": self.page_count,
            "chars_total": self.chars_total,
            "low_text_threshold": self.low_text_threshold,
            "low_text_pages": list(self.low_text_pages),
            "image_count": self.image_count,
            "extracted_at": self.extracted_at,
            "elapsed_ms": self.elapsed_ms,
            "ocr_backend": self.ocr_backend,
            "outline": [item.to_dict() for item in self.outline],
            "pages": [page.to_dict() for page in self.pages],
            "cache_hit": self.cache_hit,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentExtraction":
        return cls(
            source_file=data["source_file"],
            title=data["title"],
            sha256=data["sha256"],
            page_count=data["page_count"],
            chars_total=data["chars_total"],
            low_text_threshold=data["low_text_threshold"],
            low_text_pages=list(data.get("low_text_pages", [])),
            image_count=data.get("image_count", 0),
            extracted_at=data["extracted_at"],
            elapsed_ms=data.get("elapsed_ms", 0.0),
            ocr_backend=data.get("ocr_backend"),
            outline=[OutlineItem.from_dict(item) for item in data.get("outline", [])],
            pages=[PageExtraction.from_dict(page) for page in data.get("pages", [])],
            cache_hit=data.get("cache_hit", False),
        )


@dataclass(slots=True)
class CacheManifest:
    """SHA-256 keyed cache manifest stored alongside extracted JSON artifacts."""

    version: str = "1.0"
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "entries": self.entries}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CacheManifest":
        return cls(
            version=str(data.get("version", "1.0")),
            entries=dict(data.get("entries", {})),
        )


@dataclass(slots=True)
class BoilerplateEntry:
    """Statistics for a detected repeating header/footer/window line."""

    fingerprint: str
    sample_text: str
    position: str
    occurrences: int
    pages: list[int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CleanResult:
    """Output of boilerplate removal and duplicate line/chunk cleaning."""

    cleaned_text: str
    original_lines: int
    cleaned_lines: int
    original_chars: int
    cleaned_chars: int
    boilerplate_removed_count: int
    exact_duplicates_removed: int
    near_duplicates_removed: int
    page_count: int
    boilerplate_entries: list[BoilerplateEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_lines": self.original_lines,
            "cleaned_lines": self.cleaned_lines,
            "original_chars": self.original_chars,
            "cleaned_chars": self.cleaned_chars,
            "boilerplate_removed_count": self.boilerplate_removed_count,
            "exact_duplicates_removed": self.exact_duplicates_removed,
            "near_duplicates_removed": self.near_duplicates_removed,
            "page_count": self.page_count,
            "boilerplate_entries": [entry.to_dict() for entry in self.boilerplate_entries],
        }


@dataclass(slots=True)
class DiffReport:
    """Structured diff summary comparing two document revisions."""

    old_label: str
    new_label: str
    old_clean_stats: dict[str, Any]
    new_clean_stats: dict[str, Any]
    added_lines: int
    removed_lines: int
    unchanged_lines: int
    hunks_count: int
    similarity_ratio: float
    added_samples: list[str]
    removed_samples: list[str]
    unified_diff: str
    summary_markdown: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_label": self.old_label,
            "new_label": self.new_label,
            "old_clean_stats": self.old_clean_stats,
            "new_clean_stats": self.new_clean_stats,
            "added_lines": self.added_lines,
            "removed_lines": self.removed_lines,
            "unchanged_lines": self.unchanged_lines,
            "hunks_count": self.hunks_count,
            "similarity_ratio": round(self.similarity_ratio, 4),
            "added_samples": list(self.added_samples),
            "removed_samples": list(self.removed_samples),
            "unified_diff": self.unified_diff,
        }


@dataclass(slots=True)
class Triple:
    """Knowledge-graph entity/relation triple with provenance metadata."""

    subject: str
    subject_type: str
    predicate: str
    object: str
    object_type: str
    confidence: float = 0.75
    source_page: int | None = None
    evidence: str = ""
    extractor: str = "rule"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Triple":
        return cls(**data)
