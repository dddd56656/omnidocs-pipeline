"""omnidocs-pipeline: Document structuring, long-text diff cleaning, and KG triple extraction."""

from .models import (
    BoilerplateEntry,
    CacheManifest,
    CleanResult,
    DiffReport,
    DocumentExtraction,
    ImageMetadata,
    OCRResult,
    OutlineItem,
    PageExtraction,
    Triple,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "BoilerplateEntry",
    "CacheManifest",
    "CleanResult",
    "DiffReport",
    "DocumentExtraction",
    "ImageMetadata",
    "OCRResult",
    "OutlineItem",
    "PageExtraction",
    "Triple",
]
