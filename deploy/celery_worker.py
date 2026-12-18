"""Celery worker blueprint for asynchronous PDF extraction, OCR, and KG triple tasks.

Single-host mode:
    Call `run_extract_pipeline_sync(...)` directly — no Redis/Celery required.

Multi-service mode (via `deploy/docker-compose.yml`):
    celery -A deploy.celery_worker:celery_app worker --loglevel=info --concurrency=2
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from omnidocs.diff_cleaner import clean_text
from omnidocs.md_structurer import to_structured_markdown
from omnidocs.ocr_adapter import build_ocr_adapter
from omnidocs.pdf_extractor import extract_pdf
from omnidocs.triple_extractor import (
    OpenAICompatibleTripleExtractor,
    RuleTripleExtractor,
    export_cypher,
    export_graphml,
    export_jsonl,
)

BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")
DEFAULT_OCR_BACKEND = os.getenv("OMNIDOCS_OCR_BACKEND", "mock")


def run_extract_pipeline_sync(
    pdf_path: str,
    out_dir: str,
    *,
    ocr_backend: str = DEFAULT_OCR_BACKEND,
    allow_mock_fallback: bool = True,
    use_llm_triples: bool = False,
) -> dict[str, Any]:
    """Execute extract -> Markdown -> clean -> triples synchronously (testable without Redis)."""
    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)
    ocr = build_ocr_adapter(ocr_backend, allow_mock_fallback=allow_mock_fallback)

    doc = extract_pdf(
        pdf_path,
        cache_dir=output / "cache",
        extract_images_dir=output / "images",
        ocr_adapter=ocr,
    )
    raw_md = to_structured_markdown(doc)
    raw_md_path = output / f"{Path(pdf_path).stem}.md"
    raw_md_path.write_text(raw_md, encoding="utf-8")

    cleaned = clean_text(raw_md)
    cleaned_md_path = output / f"{Path(pdf_path).stem}.cleaned.md"
    cleaned_md_path.write_text(cleaned.cleaned_text, encoding="utf-8")

    extractor = (
        OpenAICompatibleTripleExtractor(fallback=RuleTripleExtractor())
        if use_llm_triples
        else RuleTripleExtractor()
    )
    triples = extractor.extract(cleaned.cleaned_text)
    jsonl_path = export_jsonl(triples, output / "triples.jsonl")
    graphml_path = export_graphml(triples, output / "triples.graphml")
    cypher_path = export_cypher(triples, output / "triples.cypher", jsonl_filename=jsonl_path.name)

    return {
        "source_file": doc.source_file,
        "page_count": doc.page_count,
        "low_text_pages": doc.low_text_pages,
        "cache_hit": doc.cache_hit,
        "boilerplate_removed": cleaned.boilerplate_removed_count,
        "triple_count": len(triples),
        "artifacts": {
            "raw_md": str(raw_md_path),
            "cleaned_md": str(cleaned_md_path),
            "jsonl": str(jsonl_path),
            "graphml": str(graphml_path),
            "cypher": str(cypher_path),
        },
    }


def _create_celery_app() -> Any:
    try:
        from celery import Celery  # type: ignore[import-not-found]
    except ImportError:
        return None

    app = Celery("omnidocs", broker=BROKER_URL, backend=RESULT_BACKEND)
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        timezone="UTC",
        enable_utc=True,
    )

    @app.task(name="omnidocs.extract_pdf_task", bind=True, max_retries=2, default_retry_delay=10)
    def extract_pdf_task(
        self: Any,
        pdf_path: str,
        out_dir: str,
        ocr_backend: str = DEFAULT_OCR_BACKEND,
        use_llm_triples: bool = False,
    ) -> dict[str, Any]:
        return run_extract_pipeline_sync(
            pdf_path,
            out_dir,
            ocr_backend=ocr_backend,
            allow_mock_fallback=True,
            use_llm_triples=use_llm_triples,
        )

    @app.task(name="omnidocs.ocr_page_task")
    def ocr_page_task(image_path: str, page_number: int, ocr_backend: str = DEFAULT_OCR_BACKEND) -> dict[str, Any]:
        adapter = build_ocr_adapter(ocr_backend, allow_mock_fallback=True)
        path = Path(image_path)
        result = adapter.extract_image(path.read_bytes(), filename=path.name, page_number=page_number)
        return result.to_dict()

    @app.task(name="omnidocs.extract_triples_task")
    def extract_triples_task(input_md_path: str, out_dir: str, use_llm: bool = False) -> dict[str, Any]:
        text = Path(input_md_path).read_text(encoding="utf-8")
        extractor = OpenAICompatibleTripleExtractor(fallback=RuleTripleExtractor()) if use_llm else RuleTripleExtractor()
        triples = extractor.extract(text)
        out = Path(out_dir)
        jsonl_path = export_jsonl(triples, out / "triples.jsonl")
        graphml_path = export_graphml(triples, out / "triples.graphml")
        cypher_path = export_cypher(triples, out / "triples.cypher", jsonl_filename=jsonl_path.name)
        return {
            "triple_count": len(triples),
            "jsonl": str(jsonl_path),
            "graphml": str(graphml_path),
            "cypher": str(cypher_path),
        }

    return app


celery_app = _create_celery_app()
