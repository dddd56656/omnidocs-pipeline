"""Unit and integration tests for omnidocs-pipeline (unittest + pytest compatible)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from deploy.celery_worker import run_extract_pipeline_sync
from omnidocs.cli import main as cli_main
from omnidocs.diff_cleaner import clean_text, diff_documents, line_hash, normalize_line, split_into_pages
from omnidocs.md_structurer import pages_to_markdown, structure_page_text, to_structured_markdown
from omnidocs.ocr_adapter import (
    MiniCPMVHttpAdapter,
    MockOCRAdapter,
    PaddleOCRAdapter,
    TesseractOCRAdapter,
    build_ocr_adapter,
)
from omnidocs.pdf_extractor import compute_file_sha256, extract_pdf
from omnidocs.sample_builder import build_sample_pdf
from omnidocs.triple_extractor import (
    OpenAICompatibleTripleExtractor,
    RuleTripleExtractor,
    export_cypher,
    export_graphml,
    export_jsonl,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestSampleAndPDFExtractor(unittest.TestCase):
    def test_extract_pdf_low_text_image_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pdf_path = build_sample_pdf(tmp / "synthetic.pdf")
            cache_dir = tmp / "cache"
            images_dir = tmp / "images"

            mock_ocr = MockOCRAdapter(
                responses={"page:3": "Scanned diagram caption: OmniDocs integrates PaddleOCR."}
            )
            doc1 = extract_pdf(
                pdf_path,
                cache_dir=cache_dir,
                extract_images_dir=images_dir,
                low_text_threshold=30,
                ocr_adapter=mock_ocr,
            )
            self.assertFalse(doc1.cache_hit)
            self.assertEqual(doc1.page_count, 3)
            self.assertEqual(doc1.low_text_pages, [3])
            self.assertEqual(doc1.image_count, 1)
            self.assertEqual(len(doc1.sha256), 64)
            self.assertEqual(doc1.sha256, compute_file_sha256(pdf_path))
            self.assertTrue(doc1.pages[2].is_image_only_hint)
            self.assertTrue(doc1.pages[2].ocr_applied)
            self.assertIn("PaddleOCR", doc1.pages[2].raw_text)
            saved_img = doc1.pages[2].images[0].saved_path
            self.assertIsNotNone(saved_img)
            self.assertTrue(Path(saved_img).exists())
            self.assertTrue((cache_dir / "manifest.json").exists())

            # Second run should hit SHA-256 cache manifest
            doc2 = extract_pdf(
                pdf_path,
                cache_dir=cache_dir,
                extract_images_dir=images_dir,
                low_text_threshold=30,
                ocr_adapter=mock_ocr,
            )
            self.assertTrue(doc2.cache_hit)
            self.assertEqual(doc2.chars_total, doc1.chars_total)

            # Force flag bypasses cache
            doc3 = extract_pdf(
                pdf_path,
                cache_dir=cache_dir,
                extract_images_dir=images_dir,
                low_text_threshold=30,
                ocr_adapter=mock_ocr,
                force=True,
            )
            self.assertFalse(doc3.cache_hit)

    def test_extract_missing_pdf_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            extract_pdf("nonexistent_omnidocs_file.pdf")


class TestOCRAdapters(unittest.TestCase):
    def test_mock_adapter_and_factory(self) -> None:
        adapter = build_ocr_adapter("mock", responses={"diagram.png": "hello ocr"})
        self.assertTrue(adapter.is_available())
        res = adapter.extract_image(b"\x89PNG", filename="diagram.png", page_number=2)
        self.assertEqual(res.text, "hello ocr")
        self.assertEqual(res.backend, "mock")

        fallback = adapter.extract_image(b"1234", filename="other.png", page_number=5)
        self.assertIn("Page 5", fallback.text)
        self.assertIn("mock_fallback_used", fallback.warnings)

        with self.assertRaises(ValueError):
            build_ocr_adapter("unknown-backend")

    def test_optional_adapters_report_availability_gracefully(self) -> None:
        tess = TesseractOCRAdapter(binary="definitely_nonexistent_tesseract_bin")
        self.assertFalse(tess.is_available())
        paddle = PaddleOCRAdapter()
        self.assertIsInstance(paddle.is_available(), bool)

        fb = build_ocr_adapter("minicpmv", allow_mock_fallback=True, endpoint="")
        self.assertEqual(fb.name, "mock")

    def test_minicpmv_http_payload_and_response(self) -> None:
        captured: dict[str, object] = {}

        def fake_transport(url, payload, headers, timeout):
            captured["url"] = url
            captured["payload"] = payload
            captured["headers"] = headers
            return {"choices": [{"message": {"content": "| Col A | Col B |\n| --- | --- |\n| 1 | 2 |"}}]}

        adapter = MiniCPMVHttpAdapter(
            endpoint="http://127.0.0.1:8000/v1/chat/completions",
            api_key="test-key",
            transport=fake_transport,
        )
        self.assertTrue(adapter.is_available())
        result = adapter.extract_image(b"fake-png-bytes", filename="scan.png", page_number=4)
        self.assertEqual(result.backend, "minicpm-v")
        self.assertIn("| Col A | Col B |", result.text)
        self.assertEqual(captured["url"], "http://127.0.0.1:8000/v1/chat/completions")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer test-key")
        msg_content = captured["payload"]["messages"][0]["content"]
        self.assertTrue(msg_content[1]["image_url"]["url"].startswith("data:image/png;base64,"))


class TestMarkdownStructurer(unittest.TestCase):
    def test_structure_headings_lists_tables_and_code(self) -> None:
        raw = "\n".join(
            [
                "第一章 架构设计",
                "• 支持 PDF 解析",
                "• 支持 Diff 清洗",
                "",
                "Module      Role",
                "Extractor   PDF parser",
                "Cleaner     Dedup engine",
                "",
                "from omnidocs.cli import main",
                "main(['demo'])",
                "",
                "```bash",
                "echo keep-verbatim",
                "```",
            ]
        )
        structured = structure_page_text(raw)
        self.assertIn("### 第一章 架构设计", structured)
        self.assertIn("- 支持 PDF 解析", structured)
        self.assertIn("| Module | Role |\n| --- | --- |\n| Extractor | PDF parser |", structured)
        self.assertIn("```python\nfrom omnidocs.cli import main", structured)
        self.assertIn("```bash\necho keep-verbatim\n```", structured)

    def test_frontmatter_and_page_anchors(self) -> None:
        md = pages_to_markdown(["First page content with sufficient length here.", "Short"], title="Spec: v1 #demo")
        self.assertTrue(md.startswith("---\n"))
        self.assertIn('title: "Spec: v1 #demo"', md)
        self.assertIn("## 第 1 页", md)
        self.assertIn("## 第 2 页", md)
        self.assertIn("低文本页", md)

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = build_sample_pdf(Path(tmpdir) / "doc.pdf")
            doc = extract_pdf(pdf_path, ocr_adapter=MockOCRAdapter())
            full_md = to_structured_markdown(doc)
            self.assertIn("## 第 3 页", full_md)
            self.assertIn("嵌入图片", full_md)
            self.assertIn("疑似扫描/纯图页", full_md)


class TestDiffCleaner(unittest.TestCase):
    def test_normalize_and_hash(self) -> None:
        a = "  第 1 页 / 共 4 页\u200b　OmniDocs  "
        b = "第 3 页 / 共 4 页 OmniDocs"
        self.assertEqual(normalize_line(a, mask_numbers=True), normalize_line(b, mask_numbers=True))
        self.assertEqual(line_hash(a, mask_numbers=True), line_hash(b, mask_numbers=True))

    def test_sliding_window_boilerplate_and_dedup(self) -> None:
        pages = []
        for idx in range(1, 5):
            pages.append(
                "\n".join(
                    [
                        f"## 第 {idx} 页",
                        "机密文档页眉 - 内部使用",
                        f"这是第 {idx} 页独有的核心业务说明内容，长度超过去重阈值。",
                        "这是一条跨页完全重复出现的冗余提示信息，用于验证精确去重功能。",
                        f"Page {idx} of 4 - Footer Banner",
                    ]
                )
            )
        text = "\n\n".join(pages)
        self.assertEqual(len(split_into_pages(text)), 4)

        cleaned = clean_text(text)
        self.assertNotIn("机密文档页眉 - 内部使用", cleaned.cleaned_text)
        self.assertNotIn("Footer Banner", cleaned.cleaned_text)
        self.assertEqual(cleaned.boilerplate_removed_count, 8)
        self.assertEqual(cleaned.exact_duplicates_removed, 3)
        self.assertEqual(cleaned.cleaned_text.count("这是一条跨页完全重复出现的冗余提示信息"), 1)

    def test_near_duplicate_paragraph_dedup(self) -> None:
        text = (
            "## 第 1 页\n\n"
            "OmniDocs pipeline validates extracted markdown blocks and removes redundant paragraphs cleanly before vector indexing.\n\n"
            "OmniDocs pipeline validates extracted markdown blocks and removes redundant paragraphs cleanly before vector indexing!\n"
        )
        cleaned = clean_text(text, dedup_exact_lines=False, dedup_near_paragraphs=True, near_dup_threshold=0.85)
        self.assertEqual(cleaned.near_duplicates_removed, 1)

    def test_diff_documents_on_sample_revisions(self) -> None:
        v1 = (REPO_ROOT / "samples" / "sample_doc_v1.txt").read_text(encoding="utf-8")
        v2 = (REPO_ROOT / "samples" / "sample_doc_v2.txt").read_text(encoding="utf-8")
        report, old_clean, new_clean = diff_documents(v1, v2, old_label="v1", new_label="v2")
        self.assertGreater(old_clean.boilerplate_removed_count, 0)
        self.assertGreater(new_clean.boilerplate_removed_count, 0)
        self.assertGreater(new_clean.exact_duplicates_removed, 0)
        self.assertGreater(report.added_lines, 0)
        self.assertGreater(report.hunks_count, 0)
        self.assertIn("```diff", report.summary_markdown)
        self.assertIn("Cypher", report.unified_diff)


class TestTripleExtractor(unittest.TestCase):
    def test_rule_extractor_bilingual_and_exports(self) -> None:
        text = "\n".join(
            [
                "## 第 1 页",
                "OmniDocs流水线采用pypdf解析PDF文档。",
                "三元组提取器导出为JSONL文件。",
                "图数据存储在Neo4j社区版。",
                "## 第 2 页",
                "Celery Worker runs on Redis for distributed OCR queues.",
                "OmniDocs's exporter uses GraphML format.",
            ]
        )
        triples = RuleTripleExtractor().extract(text)
        self.assertGreaterEqual(len(triples), 4)
        predicates = {t.predicate for t in triples}
        self.assertIn("USES", predicates)
        self.assertIn("EXPORTS_TO", predicates)
        self.assertIn("STORED_IN", predicates)
        self.assertTrue(any(t.source_page == 2 for t in triples))

        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir)
            jsonl_p = export_jsonl(triples, out / "triples.jsonl")
            graphml_p = export_graphml(triples, out / "triples.graphml")
            cypher_p = export_cypher(triples, out / "triples.cypher")

            # JSONL round-trip
            rows = [json.loads(line) for line in jsonl_p.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), len(triples))

            # GraphML XML validity
            tree = ET.parse(graphml_p)
            root = tree.getroot()
            ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
            edges = root.findall(".//g:edge", ns)
            nodes = root.findall(".//g:node", ns)
            self.assertEqual(len(edges), len(triples))
            self.assertGreaterEqual(len(nodes), 2)

            # Cypher validity + apostrophe escaping
            cypher_text = cypher_p.read_text(encoding="utf-8")
            self.assertIn("CREATE CONSTRAINT entity_name_unique", cypher_text)
            self.assertIn("MERGE (s:Entity", cypher_text)
            self.assertIn("OmniDocs\\'s", cypher_text)

    def test_openai_adapter_mocked_and_fallback(self) -> None:
        def fake_ok(url, payload, headers, timeout):
            return {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "```json\n"
                                '{"triples": [{"subject": "OmniDocs", "predicate": "uses", '
                                '"object": "Neo4j", "confidence": 0.95, "source_page": 1}]}\n'
                                "```"
                            )
                        }
                    }
                ]
            }

        ext = OpenAICompatibleTripleExtractor(api_key="k", transport=fake_ok)
        res = ext.extract("OmniDocs uses Neo4j.")
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].predicate, "USES")
        self.assertEqual(res[0].extractor, "openai-compatible")

        def fake_fail(url, payload, headers, timeout):
            raise RuntimeError("network down")

        ext_fb = OpenAICompatibleTripleExtractor(
            api_key="k",
            fallback=RuleTripleExtractor(),
            transport=fake_fail,
        )
        fb_res = ext_fb.extract("OmniDocs使用pypdf解析文档。")
        self.assertGreaterEqual(len(fb_res), 1)
        self.assertEqual(fb_res[0].extractor, "rule")

        ext_strict = OpenAICompatibleTripleExtractor(api_key="k", fallback=None, transport=fake_fail)
        with self.assertRaises(RuntimeError):
            ext_strict.extract("OmniDocs使用pypdf解析文档。")


class TestCLIAndWorkerBlueprint(unittest.TestCase):
    def test_cli_demo_and_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "demo"
            rc = cli_main(["demo", "--out-dir", str(out)])
            self.assertEqual(rc, 0)
            for name in (
                "sample_knowledge.md",
                "cleaned_v2.md",
                "diff_report.md",
                "diff_summary.json",
                "triples.jsonl",
                "triples.graphml",
                "triples.cypher",
            ):
                self.assertTrue((out / name).exists(), f"Missing {name}")

            # Individual subcommands
            sub_md = Path(tmpdir) / "single.md"
            self.assertEqual(
                cli_main(
                    [
                        "extract",
                        str(REPO_ROOT / "samples" / "sample_knowledge.pdf"),
                        "--out-md",
                        str(sub_md),
                        "--cache-dir",
                        str(Path(tmpdir) / "c"),
                        "--ocr",
                        "mock",
                    ]
                ),
                0,
            )
            self.assertTrue(sub_md.exists())

            sub_diff = Path(tmpdir) / "d.md"
            self.assertEqual(
                cli_main(
                    [
                        "clean-diff",
                        str(REPO_ROOT / "samples" / "sample_doc_v1.txt"),
                        str(REPO_ROOT / "samples" / "sample_doc_v2.txt"),
                        "--out-md",
                        str(sub_diff),
                    ]
                ),
                0,
            )
            self.assertTrue(sub_diff.exists())

            triples_dir = Path(tmpdir) / "t"
            self.assertEqual(
                cli_main(
                    [
                        "triples",
                        str(out / "cleaned_v2.md"),
                        "--out-dir",
                        str(triples_dir),
                    ]
                ),
                0,
            )
            self.assertTrue((triples_dir / "triples.cypher").exists())

    def test_celery_worker_sync_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            res = run_extract_pipeline_sync(
                str(REPO_ROOT / "samples" / "sample_knowledge.pdf"),
                str(Path(tmpdir) / "sync_out"),
                ocr_backend="mock",
            )
            self.assertEqual(res["page_count"], 3)
            self.assertEqual(res["low_text_pages"], [3])
            self.assertTrue(Path(res["artifacts"]["cypher"]).exists())


if __name__ == "__main__":
    unittest.main()
