"""Command-line interface for omnidocs-pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .diff_cleaner import clean_text, diff_documents
from .md_structurer import to_structured_markdown
from .ocr_adapter import MockOCRAdapter, build_ocr_adapter
from .pdf_extractor import DEFAULT_LOW_TEXT_THRESHOLD, extract_pdf
from .sample_builder import build_sample_pdf
from .triple_extractor import (
    OpenAICompatibleTripleExtractor,
    RuleTripleExtractor,
    export_cypher,
    export_graphml,
    export_jsonl,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _cmd_extract(args: argparse.Namespace) -> int:
    ocr = None
    if args.ocr:
        ocr = build_ocr_adapter(args.ocr, allow_mock_fallback=args.allow_mock_fallback)

    doc = extract_pdf(
        args.pdf,
        cache_dir=args.cache_dir,
        extract_images_dir=args.extract_images,
        low_text_threshold=args.low_text_threshold,
        ocr_adapter=ocr,
        force=args.force,
    )

    if not args.manifest_only:
        md = to_structured_markdown(doc)
        out_md = Path(args.out_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")

    summary = {
        "source_file": doc.source_file,
        "sha256": doc.sha256[:16],
        "page_count": doc.page_count,
        "chars_total": doc.chars_total,
        "low_text_pages": doc.low_text_pages,
        "image_count": doc.image_count,
        "cache_hit": doc.cache_hit,
        "ocr_backend": doc.ocr_backend,
        "out_md": None if args.manifest_only else str(args.out_md),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_clean_diff(args: argparse.Namespace) -> int:
    old_path = Path(args.old_file)
    new_path = Path(args.new_file)
    old_text = old_path.read_text(encoding="utf-8")
    new_text = new_path.read_text(encoding="utf-8")

    report, _old_clean, new_clean = diff_documents(
        old_text,
        new_text,
        old_label=old_path.name,
        new_label=new_path.name,
        window_size=args.window_size,
        min_page_ratio=args.min_page_ratio,
        dedup_exact_lines=not args.no_dedup,
    )

    if args.out_md:
        out_md = Path(args.out_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(report.summary_markdown, encoding="utf-8")
    if args.out_cleaned:
        out_cleaned = Path(args.out_cleaned)
        out_cleaned.parent.mkdir(parents=True, exist_ok=True)
        out_cleaned.write_text(new_clean.cleaned_text, encoding="utf-8")
    if args.out_json:
        out_json = Path(args.out_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "old_file": old_path.name,
        "new_file": new_path.name,
        "boilerplate_removed_old": report.old_clean_stats["boilerplate_removed_count"],
        "boilerplate_removed_new": report.new_clean_stats["boilerplate_removed_count"],
        "exact_dups_removed_new": report.new_clean_stats["exact_duplicates_removed"],
        "near_dups_removed_new": report.new_clean_stats["near_duplicates_removed"],
        "added_lines": report.added_lines,
        "removed_lines": report.removed_lines,
        "hunks_count": report.hunks_count,
        "similarity_ratio": round(report.similarity_ratio, 4),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_triples(args: argparse.Namespace) -> int:
    input_path = Path(args.input_file)
    raw_text = input_path.read_text(encoding="utf-8")
    if args.clean:
        raw_text = clean_text(raw_text).cleaned_text

    if args.extractor == "rule":
        extractor = RuleTripleExtractor()
    else:
        fallback = None if args.no_fallback else RuleTripleExtractor()
        extractor = OpenAICompatibleTripleExtractor(
            base_url=args.base_url,
            model=args.model,
            fallback=fallback,
        )

    triples = extractor.extract(raw_text)
    out_dir = Path(args.out_dir)
    jsonl_path = export_jsonl(triples, out_dir / "triples.jsonl")
    graphml_path = export_graphml(triples, out_dir / "triples.graphml")
    cypher_path = export_cypher(triples, out_dir / "triples.cypher", jsonl_filename=jsonl_path.name)

    summary = {
        "input_file": input_path.name,
        "extractor": extractor.name,
        "triple_count": len(triples),
        "jsonl": str(jsonl_path),
        "graphml": str(graphml_path),
        "cypher": str(cypher_path),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "cache"
    images_dir = out_dir / "images"

    samples_dir = REPO_ROOT / "samples"
    sample_pdf = samples_dir / "sample_knowledge.pdf"
    if not sample_pdf.exists():
        sample_pdf = out_dir / "sample_knowledge.pdf"
        build_sample_pdf(sample_pdf)

    mock_ocr = MockOCRAdapter(
        responses={
            "page:3": "扫描页演示内容：OmniDocs 集成 PaddleOCR 与 MiniCPM-V 处理低文本页面。扫描图导出为结构化 Markdown。"
        }
    )

    doc_first = extract_pdf(
        sample_pdf,
        cache_dir=cache_dir,
        extract_images_dir=images_dir,
        low_text_threshold=DEFAULT_LOW_TEXT_THRESHOLD,
        ocr_adapter=mock_ocr,
    )
    doc_second = extract_pdf(
        sample_pdf,
        cache_dir=cache_dir,
        extract_images_dir=images_dir,
        low_text_threshold=DEFAULT_LOW_TEXT_THRESHOLD,
        ocr_adapter=mock_ocr,
    )

    pdf_md_path = out_dir / "sample_knowledge.md"
    pdf_md_path.write_text(to_structured_markdown(doc_first), encoding="utf-8")

    v1_path = samples_dir / "sample_doc_v1.txt"
    v2_path = samples_dir / "sample_doc_v2.txt"
    report, _old_clean, new_clean = diff_documents(
        v1_path.read_text(encoding="utf-8"),
        v2_path.read_text(encoding="utf-8"),
        old_label=v1_path.name,
        new_label=v2_path.name,
    )
    cleaned_v2_path = out_dir / "cleaned_v2.md"
    cleaned_v2_path.write_text(new_clean.cleaned_text, encoding="utf-8")
    diff_md_path = out_dir / "diff_report.md"
    diff_md_path.write_text(report.summary_markdown, encoding="utf-8")
    diff_json_path = out_dir / "diff_summary.json"
    diff_json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    triples = RuleTripleExtractor().extract(new_clean.cleaned_text)
    jsonl_path = export_jsonl(triples, out_dir / "triples.jsonl")
    graphml_path = export_graphml(triples, out_dir / "triples.graphml")
    cypher_path = export_cypher(triples, out_dir / "triples.cypher", jsonl_filename=jsonl_path.name)

    summary = {
        "pdf": {
            "file": sample_pdf.name,
            "sha256_prefix": doc_first.sha256[:16],
            "pages": doc_first.page_count,
            "chars_total": doc_first.chars_total,
            "low_text_pages": doc_first.low_text_pages,
            "image_count": doc_first.image_count,
            "first_run_cache_hit": doc_first.cache_hit,
            "second_run_cache_hit": doc_second.cache_hit,
            "markdown_out": str(pdf_md_path),
        },
        "clean_diff": {
            "boilerplate_removed_v1": report.old_clean_stats["boilerplate_removed_count"],
            "boilerplate_removed_v2": report.new_clean_stats["boilerplate_removed_count"],
            "exact_duplicates_removed_v2": report.new_clean_stats["exact_duplicates_removed"],
            "near_duplicates_removed_v2": report.new_clean_stats["near_duplicates_removed"],
            "added_lines": report.added_lines,
            "removed_lines": report.removed_lines,
            "hunks_count": report.hunks_count,
            "similarity_ratio": round(report.similarity_ratio, 4),
            "report_md": str(diff_md_path),
            "cleaned_v2": str(cleaned_v2_path),
        },
        "triples": {
            "count": len(triples),
            "sample": [f"({t.subject}) -[{t.predicate}]-> ({t.object})" for t in triples[:5]],
            "jsonl": str(jsonl_path),
            "graphml": str(graphml_path),
            "cypher": str(cypher_path),
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnidocs",
        description="OmniDocs Pipeline: PDF -> Markdown, long-text diff cleaner, and KG triple extractor.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_extract = sub.add_parser("extract", help="Extract PDF page-by-page to structured Markdown.")
    p_extract.add_argument("pdf", help="Input PDF path.")
    p_extract.add_argument("--out-md", default="output.md", help="Output Markdown path.")
    p_extract.add_argument("--cache-dir", default=".omnidocs_cache", help="SHA-256 manifest cache directory.")
    p_extract.add_argument("--extract-images", default=None, help="Optional directory to save embedded images.")
    p_extract.add_argument("--low-text-threshold", type=int, default=DEFAULT_LOW_TEXT_THRESHOLD)
    p_extract.add_argument("--ocr", choices=["mock", "tesseract", "paddle", "paddleocr", "minicpmv"], default=None)
    p_extract.add_argument("--allow-mock-fallback", action="store_true")
    p_extract.add_argument("--force", action="store_true", help="Bypass SHA-256 cache.")
    p_extract.add_argument("--manifest-only", action="store_true", help="Skip writing Markdown file.")
    p_extract.set_defaults(func=_cmd_extract)

    p_diff = sub.add_parser("clean-diff", help="Clean boilerplate/duplicates and compute unified diff summary.")
    p_diff.add_argument("old_file", help="Older document revision path.")
    p_diff.add_argument("new_file", help="Newer document revision path.")
    p_diff.add_argument("--out-md", default="diff_report.md", help="Diff summary Markdown output.")
    p_diff.add_argument("--out-cleaned", default=None, help="Optional cleaned new-version output path.")
    p_diff.add_argument("--out-json", default=None, help="Optional structured diff JSON output path.")
    p_diff.add_argument("--window-size", type=int, default=3)
    p_diff.add_argument("--min-page-ratio", type=float, default=0.5)
    p_diff.add_argument("--no-dedup", action="store_true")
    p_diff.set_defaults(func=_cmd_clean_diff)

    p_triples = sub.add_parser("triples", help="Extract KG triples and export JSONL/GraphML/Cypher.")
    p_triples.add_argument("input_file", help="Input text or Markdown file.")
    p_triples.add_argument("--out-dir", default="triples_out", help="Directory for exported graph files.")
    p_triples.add_argument("--extractor", choices=["rule", "openai"], default="rule")
    p_triples.add_argument("--base-url", default=None)
    p_triples.add_argument("--model", default=None)
    p_triples.add_argument("--clean", action="store_true", help="Run boilerplate/dedup cleaning first.")
    p_triples.add_argument("--no-fallback", action="store_true")
    p_triples.set_defaults(func=_cmd_triples)

    p_demo = sub.add_parser("demo", help="Run full end-to-end synthetic demo pipeline.")
    p_demo.add_argument("--out-dir", default="demo_output", help="Directory to write demo artifacts.")
    p_demo.set_defaults(func=_cmd_demo)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
